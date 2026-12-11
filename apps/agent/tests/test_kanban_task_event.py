"""kanban_live.task_event: Live 12.11. flux-lucid-orbit-T4LC, Klick auf Karte 1 -> AttributeError
„kanban_store has no attribute OWNER_KINDS“ (kanban_live.py, seit #677). Positivkontrolle: auf 12e3d3be rot."""
from agent import kanban_store as ks
from agent.kanban_live import KanbanLive


def test_task_event_owner_and_system_label():
    card = {"nr": 3, "title": "Export", "state": "done"}
    own = KanbanLive.task_event({"task_event": "closed", "actor_kind": "owner"}, card)
    assert own["by"] == "Inhaber" and own["nr"] == 3 and own["event"] == "closed"
    voice = KanbanLive.task_event({"task_event": "closed", "actor_kind": "delta_voice"}, card)
    assert voice["by"] == "Inhaber"                      # Owner per Stimme (voiceauth), Review #973
    agent = KanbanLive.task_event({"task_event": "closed", "actor_kind": "agent"}, card)
    assert agent["by"] == "System"
    named = KanbanLive.task_event({"task_event": "closed", "actor_kind": "agent", "actor_label": "Timo"}, card)
    assert named["by"] == "Timo"
    assert set(ks.OWNER_KINDS) <= set(ks.ACTOR_KINDS)
