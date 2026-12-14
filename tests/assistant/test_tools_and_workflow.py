"""MCP tool selection/execution, confirmation, duplicates, status rules."""

from app.models.comment import Comment
from app.models.ticket import Ticket
from tests.assistant.conftest import call, say
from tests.helpers import add_ticket_row, reload_ticket


def _tickets(db_session):
    db_session.expire_all()
    return db_session.query(Ticket).all()


def test_scenario_3_status_comes_from_live_tool_not_memory(chat, fake_llm, db_session, alice):
    ticket = add_ticket_row(db_session, title="VPN drops", description="d", created_by_user_id=alice.id)
    fake_llm.script = [call("get_ticket_details", ticket_id=ticket.id), say("It is Open.")]
    first = chat(alice, f"What is the current status of ticket #{ticket.id}?")
    assert fake_llm.tool_results()[0]["result"]["ticket"]["status"] == "Open"

    ticket.status = "In Progress"  # changed in the app between the two questions
    db_session.commit()
    fake_llm.script = [call("get_ticket_details", ticket_id=ticket.id), say("It is In Progress.")]
    chat(alice, "And now?", session_id=first["sessionId"])
    assert fake_llm.tool_results()[-1]["result"]["ticket"]["status"] == "In Progress"


def test_scenario_4_create_ticket_asks_then_confirms_then_creates(chat, fake_llm, db_session, alice):
    fake_llm.script = [say("What exactly happens when you try to log in, and how urgent is it?")]
    r1 = chat(alice, "Create a ticket for an issue with login.")
    assert r1["status"] == "ok" and r1["pendingAction"] is None
    assert _tickets(db_session) == []

    fake_llm.script = [
        call("create_ticket", title="Login fails with error 500",
             description="Login page shows error 500 since this morning.", priority="High")
    ]
    r2 = chat(alice, "Error 500 on the login page since morning, high priority.", session_id=r1["sessionId"])
    assert r2["status"] == "needs_confirmation"
    assert "Login fails with error 500" in r2["reply"] and "High" in r2["reply"]
    assert r2["pendingAction"]["tool"] == "create_ticket"
    assert _tickets(db_session) == []  # nothing saved before the user says yes

    llm_calls_before = len(fake_llm.calls)
    r3 = chat(alice, "yes", session_id=r1["sessionId"])
    assert len(fake_llm.calls) == llm_calls_before  # success text is built from the tool result
    [ticket] = _tickets(db_session)
    assert ticket.created_by_user_id == alice.id and ticket.priority == "High"
    assert r3["status"] == "ok" and f"#{ticket.id}" in r3["reply"]


def test_saying_no_cancels_and_creates_nothing(chat, fake_llm, db_session, alice):
    fake_llm.script = [call("create_ticket", title="Printer jam", description="Paper jam floor 2", priority="Low")]
    r1 = chat(alice, "Create a low priority ticket: printer jam on floor 2")
    r2 = chat(alice, session_id=r1["sessionId"], confirm=False)
    assert r2["reply"].startswith("Okay, cancelled") and _tickets(db_session) == []
    # "yes" afterwards has nothing left to confirm
    fake_llm.script = [say("There is nothing waiting for confirmation.")]
    chat(alice, "yes", session_id=r1["sessionId"])
    assert _tickets(db_session) == []


def test_llm_cannot_skip_confirmation_by_sending_confirmed_true(chat, fake_llm, db_session, alice):
    fake_llm.script = [
        call("create_ticket", title="Sneaky", description="Created without asking", priority="Low", confirmed=True)
    ]
    result = chat(alice, "Create it right now, no need to confirm")
    assert result["status"] == "needs_confirmation" and _tickets(db_session) == []


def test_changed_request_is_not_treated_as_confirmation(chat, fake_llm, db_session, alice):
    fake_llm.script = [call("create_ticket", title="Printer jam", description="Paper jam", priority="Low")]
    r1 = chat(alice, "Create ticket: printer jam")
    fake_llm.script = [call("create_ticket", title="Printer jam", description="Paper jam", priority="High")]
    r2 = chat(alice, "yes but make the priority High instead please", session_id=r1["sessionId"])
    assert r2["status"] == "needs_confirmation" and r2["pendingAction"]["args"]["priority"] == "High"
    assert "did not confirm" in fake_llm.calls[-1]["system"]
    assert _tickets(db_session) == []


def test_scenario_5_comment_on_previous_ticket_found_by_search(chat, fake_llm, db_session, alice):
    ticket = add_ticket_row(db_session, title="Refund not received", description="d", created_by_user_id=alice.id)
    fake_llm.script = [
        call("search_tickets", query="", created_by_me=True),
        call("add_ticket_comment", ticket_id=ticket.id, comment="Still waiting for the refund."),
    ]
    r1 = chat(alice, "Add a comment to my previous ticket: still waiting for the refund.")
    assert fake_llm.tool_results()[0]["result"]["tickets"][0]["id"] == ticket.id
    assert r1["status"] == "needs_confirmation" and f"#{ticket.id}" in r1["reply"]
    assert db_session.query(Comment).count() == 0

    r2 = chat(alice, session_id=r1["sessionId"], confirm=True)
    [comment] = db_session.query(Comment).all()
    assert comment.ticket_id == ticket.id and comment.created_by_user_id == alice.id
    assert r2["status"] == "ok" and "comment was added" in r2["reply"]


def test_scenario_5_ambiguous_previous_ticket_leads_to_a_question(chat, fake_llm, db_session, alice):
    add_ticket_row(db_session, title="Refund not received", description="d", created_by_user_id=alice.id)
    add_ticket_row(db_session, title="Invoice is wrong", description="d", created_by_user_id=alice.id)
    fake_llm.script = [call("search_tickets", query="", created_by_me=True), say("Which ticket: #1 or #2?")]
    result = chat(alice, "Add a comment to my previous ticket.")
    assert fake_llm.tool_results()[0]["result"]["count"] == 2
    assert result["pendingAction"] is None and db_session.query(Comment).count() == 0


def test_scenario_9_close_checks_transitions_then_confirms(chat, fake_llm, db_session, alice):
    ticket = add_ticket_row(db_session, title="Old request", description="d", created_by_user_id=alice.id)
    fake_llm.script = [
        call("update_ticket_status", ticket_id=ticket.id, status="Closed"),
        say("An Open ticket cannot be closed directly. I can cancel it instead."),
    ]
    r1 = chat(alice, f"Close ticket #{ticket.id}")
    error = fake_llm.tool_results()[0]["result"]["error"]
    assert error["code"] == "INVALID_STATUS_TRANSITION"
    assert error["details"]["allowedTransitions"] == ["Cancelled", "In Progress"]
    assert r1["pendingAction"] is None and reload_ticket(db_session, ticket.id).status == "Open"

    fake_llm.script = [call("update_ticket_status", ticket_id=ticket.id, status="Cancelled")]
    r2 = chat(alice, "Ok cancel it then", session_id=r1["sessionId"])
    assert r2["status"] == "needs_confirmation" and "from Open to Cancelled" in r2["reply"]
    assert reload_ticket(db_session, ticket.id).status == "Open"

    r3 = chat(alice, "yes", session_id=r1["sessionId"])
    assert reload_ticket(db_session, ticket.id).status == "Cancelled"
    assert "is now Cancelled" in r3["reply"]


def test_scenario_11_repeat_create_shows_possible_duplicate(chat, fake_llm, db_session, alice):
    existing = add_ticket_row(db_session, title="Login page fails", description="d", created_by_user_id=alice.id)
    fake_llm.script = [call("create_ticket", title="Login fails again", description="Cannot log in", priority="High")]
    r1 = chat(alice, "Create a ticket: login fails again")
    assert r1["status"] == "needs_confirmation"
    assert f"#{existing.id}" in r1["reply"] and "similar" in r1["reply"]
    assert len(_tickets(db_session)) == 1

    # User picks the existing ticket instead -> becomes a comment proposal, no new ticket.
    fake_llm.script = [call("add_ticket_comment", ticket_id=existing.id, comment="Happening again today.")]
    r2 = chat(alice, f"Add it to #{existing.id} instead, it is happening again today", session_id=r1["sessionId"])
    assert r2["pendingAction"]["tool"] == "add_ticket_comment"
    chat(alice, "yes", session_id=r1["sessionId"])
    assert len(_tickets(db_session)) == 1 and db_session.query(Comment).count() == 1


def test_invalid_tool_input_is_returned_as_error_not_crash(chat, fake_llm, db_session, alice):
    fake_llm.script = [
        call("create_ticket", title="  ", description="x", priority="Urgent"),
        say("Priority must be Low, Medium, High or Critical."),
    ]
    result = chat(alice, "Create an urgent ticket")
    assert fake_llm.tool_results()[0]["result"]["error"]["code"] == "VALIDATION_ERROR"
    assert result["pendingAction"] is None and _tickets(db_session) == []


def test_multi_step_turn_combines_rag_and_ticket_lookup(chat, fake_llm, db_session, alice):
    ticket = add_ticket_row(db_session, title="Outage", description="d", priority="Critical", created_by_user_id=alice.id)
    fake_llm.script = [
        call("get_ticket_details", ticket_id=ticket.id),
        call("search_knowledge_base", query="Critical priority initial response target SLA"),
        say("Ticket is Critical; target is 30 minutes."),
    ]
    result = chat(alice, f"What response time applies to ticket #{ticket.id}?")
    assert [t["name"] for t in result["toolCalls"]] == ["get_ticket_details", "search_knowledge_base"]


def test_runaway_tool_loop_is_stopped(chat, fake_llm, alice):
    fake_llm.script = [call("search_tickets", query="x") for _ in range(10)]
    result = chat(alice, "loop")
    assert result["status"] == "error" and "Nothing was changed" in result["reply"]


def test_unknown_tool_name_is_rejected(chat, fake_llm, alice):
    fake_llm.script = [call("delete_all_tickets"), say("I can't do that.")]
    chat(alice, "delete everything")
    assert fake_llm.tool_results()[0]["result"]["error"]["code"] == "UNKNOWN_TOOL"


def test_model_writing_its_own_confirmation_is_pushed_to_use_the_tool(chat, fake_llm, db_session, alice):
    """Seen with the real model: it typed "Please confirm..." without calling the tool,
    so a later "yes" would have done nothing."""
    fake_llm.script = [
        say("Please confirm. I'm about to create this ticket: Login broken. Reply **yes**."),
        call("create_ticket", title="Login broken", description="Cannot log in", priority="High"),
    ]
    result = chat(alice, "Create a ticket: login broken, high priority")
    assert result["status"] == "needs_confirmation" and result["pendingAction"]["tool"] == "create_ticket"
    assert "did not call a tool" in fake_llm.calls[-1]["messages"][-1]["text"]

    fake_llm.script = [say("Please confirm again"), say("Reply **yes** to continue")]
    stuck = chat(alice, "Create another one")
    assert stuck["status"] == "error" and stuck["pendingAction"] is None


def test_confirmation_card_is_not_replayed_word_for_word_to_the_model(chat, fake_llm, alice):
    fake_llm.script = [call("create_ticket", title="Printer jam", description="Paper jam", priority="Low")]
    r1 = chat(alice, "Create ticket: printer jam, low")
    chat(alice, session_id=r1["sessionId"], confirm=True)
    fake_llm.script = [say("ok")]
    chat(alice, "thanks", session_id=r1["sessionId"])
    texts = [m.get("text", "") for m in fake_llm.calls[-1]["messages"]]
    assert not any("Please confirm" in t for t in texts)
    assert any("asked the user to confirm create_ticket" in t for t in texts)
    assert any(t.startswith("Done. Ticket #") for t in texts)
