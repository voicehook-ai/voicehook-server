"""Bewertung je Eintrag des Abgleichs alter Worker gegen Delta 2 (scripts/delta2_parity.py, Review #970).

Schlüssel "<art>:<wert>" (art = topic | rpc | room). Status:
- "da":    Delta 2 behandelt es (der Test prüft, dass der Code es wirklich enthält)
- "weg":   bewusst weggelassen, mit Grund
- "fehlt": fehlt noch, mit Plan (Block 2 vom 12.11., Inhabers Freigabe „Delta-2-Vorschlag mit künftig gefällt mir“)
Ein neuer Eintrag im alten Worker ohne Bewertung macht test_delta2_parity rot."""

from __future__ import annotations

PARITY: dict[str, tuple[str, str]] = {
    # ---- Datenkanal-Topics ----
    "topic:operator.say": ("da", "Ansage eines Agenten, gesprochen ohne Verlauf (worker.on_data)"),
    "topic:operator.status": ("da", "Board in den Lageblock (state.board)"),
    "topic:operator.activity": ("da", "Aktivität in den Lageblock (state.activity)"),
    "topic:delta.tell": ("da", "nur eigener Agent; --wörtlich spricht den Text, sonst in Deltas Worten; Vorrang ohne Warteschlange sofort"),
    "topic:delta.decide": ("da", "Klick auf Entscheidung (board.py, #966)"),
    "topic:operator.decision_ack": ("da", "Zustell-Quittung (board.py, #966)"),
    "topic:operator.leave": ("da", "Session-Ende räumt Board und Karten (board.py, #966)"),
    "topic:operator.card": ("da", "Server-Karte für neu geladene Browser (board.py); Ansage neuer Karten fehlt noch"),
    "topic:operator.goal": ("da", "Leitstern-Vorschlag eigener Agenten (board.py, KanbanLive)"),
    "topic:delta.goals": ("da", "Ziele des Inhabers (board.py, KanbanLive)"),
    "topic:vh.goals": ("da", "Leitsterne geändert, neu lesen (board.py, KanbanLive)"),
    "topic:operator.transcript_request": ("da", "Verlauf abrufen, nur eigene Agenten (#970)"),
    "topic:operator.alive": ("da", "Lebenszeichen (alive.OperatorAlive): Lageblock und Weitergabe sagen „nicht erreichbar“"),
    "topic:operator.interrupt": ("da", "eigener Agent stoppt Deltas Satz (session.interrupt), Gast bekommt delta.msg"),
    "topic:operator.visual": ("da", "Form/Emotion eines Agenten als vh.visual an alle, ohne Sprache; 1 Form je 2 s, Verworfenes gezählt"),
    "topic:operator.persona": ("weg", "Agent ersetzt Deltas Prompt: in Delta 2 fester Kern, Regeln nur über delta-rule eigener Agenten"),
    "topic:operator.inject": ("weg", "Agent schiebt Text in Deltas Verlauf: Gast-Injektion, in Delta 2 nur Lageblock als Daten"),
    "topic:operator.mode": ("weg", "Moduswechsel (Live/Power) gehört zum alten Worker; Delta 2 läuft nur im Normalmodus"),
    "topic:delta.unsaid": ("weg", "Liste nicht gesagter Sätze der Nachfilter; Delta 2 hat keine Nachfilter (AGT-R36)"),
    "topic:delta.human": ("da", "Mikro/Ton aus, weg als Attribute am Menschen (humanstate); niemand hört zu: keine Ansage, Status dropped/muted, zurück ein Satz"),
    "topic:delta.lang": ("da", "Umschalter der Seite und Sprachbefehl (nur Menschen), vh.lang in den Raum-Metadaten; STT, Stimme, Kern, fester Satz"),
    "topic:delta.voice": ("da", "Stimmwahl der Seite (nur Menschen), ack, Attribut vh.delta_voice; eigene Stimme sichtbar abgelehnt"),
    "topic:delta.takt": ("da", "Regler und Sprachbefehl (nur Menschen), statustakt-Logik, Ansage nur in echter Pause und nie in der Stille, Quelle nur eigene Agenten"),
    "topic:delta.sessions": ("da", "Sessions im Call vom Server (nur ohne Teilnehmer) im Lageblock als Daten, mit Anzahl statt stiller Kürzung"),
    "topic:client.audio.stats": ("da", "Audio-Statistik des Browsers als eine Logzeile (clientaudio), nur Menschen, nur Kennzahlen"),
    # ---- RPC-Methoden ----
    "rpc:vh.decide": ("da", "Entscheidungen anlegen (decisions.Hub)"),
    "rpc:vh.decisions": ("da", "Entscheidungen auflisten (decisions.Hub)"),
    "rpc:vh.delta_notes": ("da", "delta-rule/delta-note, nur eigene Agenten (#969)"),
    "rpc:vh.tasks": ("da", "Konto-Kanban (KanbanLive)"),
    "rpc:vh.question_check": ("da", "Fragen-Check für Agenten (question_check.py, worker._build_qnet): nötig auch ohne Nachfilter, prüft Agenten-Boards, nie eine Karte"),
    # ---- Raum-Ereignisse ----
    "room:data_received": ("da", "Datenpakete (worker.on_data, board.on_packet)"),
    "room:participant_connected": ("da", "Teilnehmer, Board-Replay, SenderGate (worker.track, board.on_connected)"),
    "room:participant_disconnected": ("da", "Teilnehmer weg, offene Weitergaben markiert (state.leave, board)"),
    "room:participant_attributes_changed": ("da", "Attribute wie vh.owner_agent neu lesen (worker.track)"),
    "room:track_published": ("da", "Eingang folgt dem hörbaren Mikro (worker.follow_live_input)"),
    "room:track_unpublished": ("da", "Eingang folgt dem hörbaren Mikro (worker.follow_live_input)"),
    "room:track_muted": ("da", "Eingang folgt dem hörbaren Mikro (worker.follow_live_input)"),
    "room:track_unmuted": ("da", "Eingang folgt dem hörbaren Mikro (worker.follow_live_input)"),
    "room:track_subscribed": ("da", "zweiter Mensch mit eigener Spracherkennung (extrahumans.ExtraHumans), Mitschrift an alle, Finals an die Agenten"),
    "room:track_unsubscribed": ("da", "wie track_subscribed: Strom endet"),
    "room:room_metadata_changed": ("da", "Sprache vh.lang (langvoice.py); vh.solo nicht: Delta 2 kennt nur den Normalmodus (wie operator.mode)"),
}


# Spalte „sichtbar“ (Review #971): wie ein Agent oder Mensch merkt, dass etwas in Delta 2 bewusst fehlt.
# Pflicht für jedes „weg“; der Test prüft es.
VISIBLE: dict[str, str] = {
    "topic:operator.persona": "delta.msg an den Agenten einmal je Session mit Hinweis auf delta-rule, jedes Paket im Log gezählt",
    "topic:operator.inject": "delta.msg an den Agenten einmal je Session mit Hinweis auf say, Board, Aktivität, Log gezählt",
    "topic:operator.mode": "delta.msg an den Agenten; der Modus-Schalter der Seite wechselt über den Server den Worker",
    "topic:delta.unsaid": "nichts zu melden: Delta 2 schickt der Seite nie eine Liste nicht gesagter Sätze, die Seite fragt also nie",
}
