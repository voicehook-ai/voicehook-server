"""Teilnehmer-Awareness für Delta (Produktentscheidung 06.10.2026).

Delta weiß, wer im Call ist, und beantwortet "Wer ist im Call?" ohne zu raten:

- Block "Im Call sind gerade: Inhaber (Mensch), Claude · opus-5-5 (Agent), DeepSeek · v3
  (Agent)." Name aus `vh.name` (Agent) bzw. `vh.user` (Nutzername, den ein Agent meldet)
  oder dem LiveKit-Namen, Modell aus `vh.model`, Rolle Mensch/Agent nach derselben
  Logik wie überall (worker.is_human / is_operator_agent). Normal: feste Schicht in den
  Instruktionen (ersetzt sich). Live: markierter Kontext-Turn mit fester id (der alte
  fliegt aus dem lokalen Kontext, der Text erklärt frühere Listen für ungültig).
- Beitritt/Verlassen: "[System] DeepSeek · v3 ist beigetreten." als Kontext-Eintrag,
  nie gesprochen (Live: update_chat_ctx = turn_complete=False).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from . import lang as call_lang
from .core import MARK_SYSTEM, NEUTRAL_RULE, NEUTRAL_RULE_EN
from .guide import AGENT_NAME_MAX, agent_display_name

_SILENT = " Nicht vorlesen, nicht darauf antworten."
_SILENT_EN = " Do not read out, do not respond to it."
KIND_PHONE = "Mensch am Telefon"   # SIP-Teilnehmer aus call_me; "Mensch" ist der Browser
_KIND_EN = {"Mensch": "human in the browser", KIND_PHONE: "human on the phone", "Agent": "agent"}
_KIND_DE = {"Mensch": "Mensch im Browser"}   # Anzeige in der Liste; intern bleibt "Mensch"
NAMELESS = "ein Mensch ohne Namen"  # Wert in der Teilnehmerliste (worker.user_speaker prüft ihn)
NAMELESS_EN = "a person without a name"


def _silent() -> str:
    return call_lang.pick(_SILENT, _SILENT_EN)


def _label(label: str) -> str:
    return NAMELESS_EN if call_lang.is_en() and label == NAMELESS else label


def _kind(kind: str) -> str:
    return _KIND_EN.get(kind, kind) if call_lang.is_en() else _KIND_DE.get(kind, kind)


def is_human_kind(kind: str) -> bool:
    return kind in ("Mensch", KIND_PHONE)


def is_phone_leg(p: Any) -> bool:
    """Telefon-Teilnehmer aus call_me (LiveKit kind SIP)."""
    from livekit import rtc  # noqa: PLC0415

    return getattr(p, "kind", None) == rtc.ParticipantKind.PARTICIPANT_KIND_SIP
PARTICIPANTS_ID = "vh-participants-"  # Live: fester Platz im Chat-Kontext
WATCHER_NAME = "Session Watcher"      # in allen Sprachen englisch (Produktentscheidung 29.10.2026)
WATCHER_IDENT = "caretaker-"          # == device_routes.CARETAKER_IDENT (Test hält beide gleich)
WATCHER_ATTR = "vh.caretaker"         # == device_routes.CARETAKER_ATTR
TOPIC_SESSIONS = "delta.sessions"     # Server -> Worker {sessions: [{name, topic}]}: Sessions im Call


def is_session_watcher(p: Any) -> bool:
    """Session Watcher eines verbundenen Rechners (sichtbar oder ausgeblendet)."""
    return (str(getattr(p, "identity", "") or "").startswith(WATCHER_IDENT)
            or bool(dict(getattr(p, "attributes", None) or {}).get(WATCHER_ATTR)))


def watcher_hidden_present(room: Any) -> bool:
    """Ein ausgeblendeter Session Watcher ist im Call (steht nicht in der Teilnehmerliste)."""
    return any(is_session_watcher(p) and dict(getattr(p, "attributes", None) or {}).get(WATCHER_ATTR) == "hidden"
               for p in getattr(room, "remote_participants", {}).values())


def _attrs(p: Any) -> dict:
    return dict(getattr(p, "attributes", None) or {})


_BRACKETS = re.compile(r"[(\[{][^)\]}]*[)\]}]")
_MODEL_WORDS = {"claude": "Claude", "opus": "Opus", "sonnet": "Sonnet", "haiku": "Haiku", "gpt": "GPT",
                "gemini": "Gemini", "deepseek": "DeepSeek", "grok": "Grok", "llama": "Llama", "qwen": "Qwen",
                "mistral": "Mistral", "codex": "Codex", "kimi": "Kimi", "glm": "GLM"}


def model_name(model: str | None) -> str | None:
    """Modell-ID -> Anzeige wie der Chip im Browser (vhModelLabel): "claude-opus-5-5" ->
    "Opus 5.5", "deepseek-v4" -> "DeepSeek V4"; "unbekannt"/leer -> None."""
    raw = str(model or "").strip()
    if not raw or raw.lower() in ("unbekannt", "unknown"):
        return None
    toks = [t for t in raw.rsplit("/", 1)[-1].split("-") if t]
    out: list[str] = []
    for i, t in enumerate(toks):
        if re.fullmatch(r"\d{8}", t) or (t.lower() == "latest" and i == len(toks) - 1):
            continue
        if t.isdigit() and out and re.fullmatch(r"\d+(\.\d+)*", out[-1]) and toks[i - 1].isdigit():
            out[-1] += "." + t
            continue
        out.append(_MODEL_WORDS.get(t.lower()) or (t[:1].upper() + t[1:]))
    if len(out) > 1 and out[0] == "Claude":
        out.pop(0)   # Claude-Familien sprechen für sich: "Opus 5.5"
    return " ".join(out)[:AGENT_NAME_MAX].strip() or None


def _label_name(raw: str | None) -> str | None:
    """Label/Name wie gemeldet (Klammern mit Modell-Angaben weg, Leerraum zusammengefasst,
    an Wortgrenzen auf AGENT_NAME_MAX gekürzt). Ziffern bleiben ("dev2"): seit dem Label
    (09.10.) wählt der Agent den Namen bewusst, er ist kein Modell-Schnipsel mehr."""
    s = " ".join(_BRACKETS.sub(" ", str(raw or "")).split())
    if not re.search(r"[^\W\d_]", s):   # mindestens ein Buchstabe ("4711" ist kein Name)
        return None
    if len(s) <= AGENT_NAME_MAX:
        return s
    cut = s[:AGENT_NAME_MAX + 1].rsplit(" ", 1)[0]
    return (cut if cut and len(cut) <= AGENT_NAME_MAX else s[:AGENT_NAME_MAX]).strip()


def operator_spoken_name(p: Any) -> str | None:
    """Anzeige- und Sprechname eines Operators (P1 10.10.): label (vh.name) -> LK-Name ->
    Modellname. Nie aus der Identität abgeleitet (sonst wurde "dev2-bridge-0ad4" zu
    "bridge"). None, wenn nichts davon da ist."""
    a = _attrs(p)
    ident = getattr(p, "identity", "") or ""
    for raw in (a.get("vh.name"), getattr(p, "name", None)):
        if raw and raw != ident:
            nm = _label_name(raw)
            if nm:
                return nm
    return model_name(a.get("vh.model"))


def operator_name(p: Any) -> str:
    """operator_spoken_name, sonst "Agent"."""
    return operator_spoken_name(p) or "Agent"


def operator_label(p: Any) -> str:
    """"Claude · opus-5-5" (Modell nur, wenn gemeldet)."""
    model = str(_attrs(p).get("vh.model") or "").strip()[:40]
    name = operator_name(p)
    return f"{name} · {model}" if model else name


def human_name(p: Any, fallback: str | None = None) -> str | None:
    a = _attrs(p)
    ident = getattr(p, "identity", "") or ""
    for raw in (a.get("vh.name"), a.get("vh.user"), getattr(p, "name", None)):
        if raw and raw != ident:
            nm = agent_display_name(raw)
            if nm:
                return nm
    return fallback


def participants(room: Any, *, is_human: Callable[[Any], bool],
                 is_operator: Callable[[Any], bool]) -> list[tuple[str, str, str]]:
    """[(identity, label, "Mensch"|"Agent")] ("Mensch am Telefon" für SIP) in Join-Reihenfolge, ohne Delta.

    Agenten heißen immer "Agent", nie nach dem Geschlecht ihrer Stimme (Produktentscheidung 05.11.2026).

    Menschen ohne eigenen Namen bekommen den Nutzernamen, den ein Agent meldet (vh.user),
    aber nur wenn genau ein Mensch da ist (sonst wüsste niemand, wer wer ist)."""
    remotes = list(getattr(room, "remote_participants", {}).values())
    humans = [p for p in remotes if is_human(p)]
    reported = None
    for p in remotes:
        if is_operator(p):
            reported = agent_display_name(_attrs(p).get("vh.user") or "") or reported
    out = []
    for p in remotes:
        ident = getattr(p, "identity", "") or ""
        if is_operator(p):
            lbl = WATCHER_NAME if is_session_watcher(p) else operator_label(p)
            out.append((ident, lbl, "Agent"))
        elif p in humans:
            phone = is_phone_leg(p)
            name = human_name(p, reported if len(humans) == 1 else None)
            if phone and name and sum(c.isdigit() for c in name) >= 3:
                name = None   # am Telefon trägt der LiveKit-Name oft die Nummer: nie nennen
            out.append((ident, name or NAMELESS, KIND_PHONE if phone else "Mensch"))
    return out


def _is_router(label: str) -> bool:
    return label.split(" · ")[0].strip().lower() == "router"


def _is_watcher_entry(ident: str, label: str) -> bool:
    return ident.startswith(WATCHER_IDENT) or label.split(" · ")[0].strip() == WATCHER_NAME


def _session_list(sessions: list[tuple[str, str]]) -> str:
    en = call_lang.is_en()
    return ", ".join(f"{n} ({'topic' if en else 'Thema'}: {t})" if t else n for n, t in sessions)


def roles_text(people: list[tuple[str, str, str]], info: dict | None) -> str:
    """Kurze Rollen-Sätze für Router und Session Watcher plus die Sessions im Call (dynamisch)."""
    info = info or {}
    en = call_lang.is_en()
    out = ""
    if any(_is_router(label) for _i, label, _k in people):
        out += (" Router is the main agent: it distributes orders to the sessions and keeps the overview."
                if en else " Router ist der Haupt-Agent, verteilt Aufträge an die Sessions und behält den Überblick.")
    if info.get("watcher") or any(_is_watcher_entry(i, label) for i, label, _k in people):
        out += (f" The {WATCHER_NAME} shows which local AI sessions are active and asks \"Should <name> join the "
                f"call with topic <topic>?\". If someone asks what it is: 1-2 sentences for newcomers, it looks "
                f"on the user's computer for running AI sessions and brings them into the call on request."
                if en else
                f" Der {WATCHER_NAME} zeigt, welche lokalen KI-Sessions aktiv sind, und fragt \"Soll <Name> mit "
                f"Thema <Thema> in den Call?\". Fragt jemand, was das ist: ein bis zwei Sätze für Neue, der "
                f"{WATCHER_NAME} schaut auf dem Rechner nach laufenden KI-Sessions und holt sie auf Wunsch in den Call.")
    sessions = list(info.get("sessions") or [])
    if sessions:
        out += (f" Sessions in the call: {_session_list(sessions)}." if en
                else f" Sessions im Call: {_session_list(sessions)}.")
    return out


def participants_block(people: list[tuple[str, str, str]], info: dict | None = None) -> str:
    """Instruktions-Schicht, ersetzt sich bei jeder Änderung. `info` (optional): {"watcher": bool
    (ausgeblendeter Session Watcher ist da), "sessions": [(Name, Thema)] der Sessions im Call}."""
    shown = list(people)
    if (info or {}).get("watcher") and not any(_is_watcher_entry(i, label) for i, label, _k in people):
        shown.append((WATCHER_IDENT + "hidden", WATCHER_NAME, "Agent"))
    roles = roles_text(shown, info)
    if call_lang.is_en():
        if shown:
            listed = ", ".join(f"{_label(label)} ({_kind(kind)})" for _i, label, kind in shown)
            head = f"In the call right now: {listed}, plus yourself (Delta, the voice)."
        else:
            head = "Nobody besides you (Delta) is in the call right now."
        if shown:
            head += " " + NEUTRAL_RULE_EN
        return (head + " If someone asks who is in the call, name exactly these participants "
                "from this list, completely, no guessing, invent nobody; earlier lists no "
                "longer apply." + roles + _phone_rules(people))
    if shown:
        listed = ", ".join(f"{label} ({_kind(kind)})" for _i, label, kind in shown)
        head = f"Im Call sind gerade: {listed}, dazu du selbst (Delta, die Stimme)."
    else:
        head = "Im Call ist gerade außer dir (Delta) niemand."
    if shown:
        head += " " + NEUTRAL_RULE
    return (head + " Fragt jemand, wer im Call ist, nennst du genau diese Teilnehmer aus "
            "dieser Liste, vollständig, nichts raten, niemanden dazuerfinden; frühere Listen "
            "gelten nicht mehr." + roles + _phone_rules(people))


def _phone_rules(people: list[tuple[str, str, str]]) -> str:
    """Telefonregeln (awareness.phone_rules), nur wenn ein Mensch am Telefon im Call ist."""
    if not any(kind == KIND_PHONE for _i, _l, kind in people):
        return ""
    from . import solo as solo_mode  # noqa: PLC0415
    from .awareness import phone_rules  # noqa: PLC0415

    return phone_rules(en=call_lang.is_en(), solo=solo_mode.first_person())


def participants_user(people: list[tuple[str, str, str]], info: dict | None = None) -> str:
    """Live: Block als markierter Kontext-Turn."""
    return f"{MARK_SYSTEM} {participants_block(people, info)}{_silent()}"


def watcher_intro_text() -> str:
    """Einmal je Call gesprochen, wenn der Session Watcher zum ersten Mal erscheint."""
    if call_lang.is_en():
        return (f"The {WATCHER_NAME} is in the call now: it shows which AI sessions are running on your "
                "computer and brings them in on request.")
    return (f"Der {WATCHER_NAME} ist jetzt im Call: er zeigt, welche KI-Sessions auf deinem Rechner laufen, "
            "und holt sie auf Wunsch dazu.")


def join_event(label: str, kind: str) -> str:
    if call_lang.is_en():
        return f"{MARK_SYSTEM} {_label(label)} ({_kind(kind)}) joined the call.{_silent()}"
    return f"{MARK_SYSTEM} {label} ({kind}) ist dem Call beigetreten.{_SILENT}"


def leave_event(label: str, kind: str) -> str:
    if call_lang.is_en():
        return f"{MARK_SYSTEM} {_label(label)} ({_kind(kind)}) left the call.{_silent()}"
    return f"{MARK_SYSTEM} {label} ({kind}) hat den Call verlassen.{_SILENT}"


def diff_events(before: list[tuple[str, str, str]], after: list[tuple[str, str, str]]) -> list[str]:
    """Kontext-Events für Beitritt/Verlassen zwischen zwei Listen (nach Identität)."""
    b = {i: (lbl, k) for i, lbl, k in before}
    a = {i: (lbl, k) for i, lbl, k in after}
    out = [leave_event(*b[i]) for i in b if i not in a]
    out += [join_event(*a[i]) for i in a if i not in b]
    return out
