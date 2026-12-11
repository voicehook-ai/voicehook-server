"""Delta reicht weiter, wenn er etwas nicht weiß oder nicht kann (Produktentscheidung 23.10.2026).

Live-Befund (Raum lucid-vivid-nova-Z3WT, 23.10.): Delta antwortete auf Fragen, die nur ein Helfer
bzw. der Router beantworten konnte. Zweimal war Delta direkt angesprochen (address by=delta,
wake=none): niemand wurde geweckt, Delta antwortete "aus dem Status". Dreimal verwarf der
Ausgabefilter eine Antwort mit behauptetem Weiterleiten (outfilter invented:forward/send): Delta
WOLLTE weiterreichen, hatte aber kein Werkzeug dafür, und der Prompt sagte nur "Ich prüfe das
gerade." (ein Satz ohne Wirkung, wenn der Turn an Delta ging).

Hier die reine Logik dazu, die Wirkung baut relay.py (operator_route):
  - responsibility_block: je Agent bzw. Helfer eine Zuständigkeitszeile (Name, Projekt, woran er
    arbeitet, wozu er vorbereitete Antworten hat), damit Delta weiß, wohin.
  - excerpt: der zusammenhängende Gesprächsabschnitt zur Frage, für den Geweckten (Relay-Helfer
    und Datenkanal-Joins sehen kein Transkript).
  - route_payload: das Ereignis an den Zuständigen. Es hat die Form eines finalen Nutzer-Turns
    (topic transcript, nur an die Identität des Agenten), damit Bridge, MCP, CLI und deren
    Datenkanal-Weiche es heute schon als "an dich, routed_by_delta, wecken" verstehen; Relay-Helfer
    bekommen es über to_kind helper in ihre Inbox, wie eine Anrede beim Namen.
Kein Modellurteil als Gate: Delta (das Modell) schlägt Ziel und Themenanfang vor, Code prüft das
Ziel gegen den Raum, schneidet den Ausschnitt und stellt zu. Inhalte nur im Ereignis, nie im Log.
"""

from __future__ import annotations

import re
import secrets
import time
from collections.abc import Iterable

from .helpers import DOING_MAX, TEXT_MAX

USER_TURN_MAX = 2000     # = bridge.USER_TURN_MAX (Transportgrenze der Helfer-Inbox, Test prüft Gleichheit)

ROUTE_ID_PREFIX = "route-"
FAQ_PER_ROW = 3          # wie relay.helper_boards (faq[:3] je Eintrag)


def _cut(s: object, n: int) -> str:
    t = " ".join(str(s or "").split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def _faq_questions(board: dict | None) -> list[str]:
    out: list[str] = []
    for m in (board or {}).get("meta") or []:
        if not isinstance(m, dict):
            continue
        for f in m.get("faq") or []:
            if isinstance(f, dict) and f.get("q"):
                out.append(_cut(f["q"], TEXT_MAX))
    return out[:FAQ_PER_ROW]


def responsibility_row(name: str, kind: str, board: dict | None, project: str, en: bool) -> str:
    b = board or {}
    who = (("helper " if en else "Helfer ") if kind == "helper" else ("agent " if en else "Agent ")) + name
    bits = [("project " if en else "Projekt ") + project]
    if b.get("doing"):
        bits.append(("works on: " if en else "arbeitet an: ") + _cut(b["doing"], DOING_MAX))
    if b.get("open"):
        bits.append(("open: " if en else "offen: ") + ", ".join(_cut(x, TEXT_MAX) for x in list(b["open"])[:2]))
    faq = _faq_questions(b)
    if faq:
        bits.append(("prepared answers on: " if en else "vorbereitete Antworten zu: ") + " | ".join(faq))
    return f"{who}: " + "; ".join(bits) + "."


def responsibility_block(rows: Iterable[str], en: bool, *,
                         helpers_by_project: dict[str, list[str]] | None = None) -> str:
    """Zuständigkeitskarte für Delta; leer ohne Agenten/Helfer. Helfer stehen mit Board und
    vorbereiteten Antworten im Stand der Helfer-Sessions; hier nur Projekt -> Helfer-Namen."""
    rows = [r for r in rows if r]
    if helpers_by_project:
        groups = "; ".join(f"{p}: {', '.join(ns)}" for p, ns in helpers_by_project.items())
        rows.append(("Helpers by project (details in the helper status above): " if en else
                     "Helfer nach Projekt (Details im Stand der Helfer-Sessions oben): ") + groups + ".")
    if not rows:
        return ""
    head = (" Who is responsible (for ask_agent): " if en else " Wer zuständig ist (für ask_agent): ")
    return head + " ".join(rows)


# ---- Gesprächsabschnitt zur Frage -------------------------------------------------------------- #
# Warum kein festes Zeilenfenster (Produktentscheidung 23.10.): wie weit ein Thema zurückreicht, weiß nur, wer
# das Gespräch versteht. Delta nennt den Themenanfang (topic_start: ein paar wörtliche Worte aus dem
# Turn, mit dem das Thema begann); Code sucht diesen Turn und nimmt alles ab dort bis jetzt. Nennt
# Delta keinen bzw. findet Code ihn nicht, gilt der kleinste zusammenhängende Abschnitt: die Frage
# selbst und die Äußerung direkt davor, auf die sie sich bezieht ("Was heißt das?" braucht genau
# diese). Einzige Grenze ist die Transportgrenze der Helfer-Inbox (bridge.USER_TURN_MAX), dann
# fallen die ältesten Zeilen weg, die Frage nie.

def _norm(s: str) -> str:
    return " ".join(re.findall(r"\w+", (s or "").lower()))


def _starts_here(text: str, start: str) -> bool:
    n, s = _norm(text), _norm(start)
    return bool(s) and s in n


def excerpt(lines: list[tuple[str, str]], topic_start: str | None, *, limit: int = USER_TURN_MAX) -> list[tuple[str, str]]:
    """`lines` = [(Sprecher, Text)] in Reihenfolge, letzte = jüngste. -> der Abschnitt ab dem Turn
    mit `topic_start` (jüngster Treffer), sonst die letzten zwei Äußerungen; höchstens `limit`
    Zeichen (älteste fallen zuerst weg)."""
    lines = [(w, " ".join(t.split())) for w, t in lines if t and t.strip()]
    if not lines:
        return []
    start = None
    if topic_start and _norm(topic_start):
        start = next((i for i in range(len(lines) - 1, -1, -1) if _starts_here(lines[i][1], topic_start)), None)
    part = lines[start:] if start is not None else lines[-2:]
    while len(part) > 1 and sum(len(w) + len(t) + 3 for w, t in part) > limit:
        part = part[1:]
    return part


def excerpt_text(part: list[tuple[str, str]]) -> str:
    return " / ".join(f"{w}: {t}" for w, t in part)


def route_text(question: str, why: str | None, part: list[tuple[str, str]], en: bool, tell: bool = True) -> str:
    """Lesbarer Text des Ereignisses: Frage, Grund, Abschnitt (alte CLI/Bridge lesen nur `text`)."""
    q = " ".join((question or "").split())
    head = ("Delta hands you this question from the person in the call" if en else
            "Delta gibt dir diese Frage der Person im Call")
    tail = []
    if why:
        tail.append(("Why you: " if en else "Warum du: ") + " ".join(why.split()))
    if part:
        tail.append(("Conversation on it: " if en else "Gespräch dazu: ") + excerpt_text(part))
    body = f"{head}: {q}"
    if tail:
        body += " (" + "; ".join(tail) + ")"
    # Antwortweg je Empfänger (Review #929): tell-delta (#897) nur für eigene CLI-Agenten, on_tell lehnt
    # Gäste ab (not_owner_agent), MCP/Bridge haben kein tell-delta -> dort weiter say.
    if tell:
        reply = (" Answer with tell-delta; Delta speaks your answer to the person." if en else
                 " Antworte per tell-delta, Delta spricht deine Antwort.")
    else:
        reply = (" Answer it with say; Delta tells the person you are on it." if en else
                 " Antworte per say; Delta hat der Person gesagt, dass du dran bist.")
    return (body + reply)[: USER_TURN_MAX]


# Schmalste Regel (AGT-R36, Review #929): (1) "marker": die Frage beginnt mit core.MARK_SYSTEM, so beginnt
# JEDE Systemzeile des Codes (participants.join_event/leave_event/participants_user). (2) "ctx_match": der Kern
# einer [System]-Zeile, die gerade in Deltas Verlauf steht, steckt fast wörtlich in der Frage. Freitext wie
# "hat den Call verlassen" oder "nicht vorlesen" sagt auch die Person (Messung 11.11.: Inhaber „Jemand hat den
# Call verlassen, steht hier.“), darum keine Wendungen ohne Anker.
SYSTEM_CTX_MIN = 15   # Kern kürzer: nie als Treffer (sonst träfe "ein Agent (Agent)" jede Frage an ein Agent)


def _sys_core(line: str) -> str:
    from .core import MARK_SYSTEM  # noqa: PLC0415

    t = line.strip()
    t = t[len(MARK_SYSTEM):] if t.startswith(MARK_SYSTEM) else t
    t = re.split(r"\s(?:Nicht vorlesen|Do not read)", t, maxsplit=1)[0]
    return " ".join(re.sub(r"[^\w ]+", " ", t.lower()).split())


def system_line_rule(question: str | None, recent_system: list[str] | None = None) -> str | None:
    """Systemzeile statt Frage der Person? -> Regelname ("marker" | "ctx_match") oder None. Live 10.11.,
    calm-lucid-cobalt-JP8W: Delta gab Nina "[System] Nina … ist dem Call beigetreten. Nicht vorlesen …" als
    Frage weiter. Code entscheidet, nicht das Modell."""
    from .core import MARK_SYSTEM  # noqa: PLC0415

    q = (question or "").strip()
    if q.startswith(MARK_SYSTEM):
        return "marker"
    nq = " ".join(re.sub(r"[^\w ]+", " ", q.lower()).split())
    for line in recent_system or []:
        core = _sys_core(line)
        if len(core) >= SYSTEM_CTX_MIN and core in nq:
            return "ctx_match"
    return None


def is_system_line(question: str | None, recent_system: list[str] | None = None) -> bool:
    return system_line_rule(question, recent_system) is not None


def route_payload(*, op: str, label: str, question: str, why: str | None, part: list[tuple[str, str]],
                  helper: dict | None, en: bool, speaker: str = "", tell: bool = True) -> dict:
    """Ereignis an den Zuständigen (Form: finaler Nutzer-Turn, siehe Moduldoku).

    Agent: addressed_ids [op], addressed_by delta_route, routed_by_delta, wake scope agents.
    Helfer: to_kind helper, to/to_key/to_op, wake scope helper (in die Inbox des Helfers über den
    Relay von `op`). Zusätzlich strukturiert: delta_route {question, why, excerpt[{who, text}]}."""
    text = route_text(question, why, part, en, tell)
    out: dict = {"id": ROUTE_ID_PREFIX + secrets.token_hex(6), "role": "user", "final": True,
                 "text": text, "ts": time.time(), "routed_by_delta": True,
                 "delta_route": {"question": " ".join((question or "").split())[:USER_TURN_MAX],
                                 **({"why": " ".join(why.split())[:300]} if why else {}),
                                 "excerpt": [{"who": w, "text": t} for w, t in part]}}
    if speaker:
        out["speaker"] = speaker
    if helper:
        out.update({"addressed_ids": [], "addressed_to": [helper["name"]], "addressed_by": "helper",
                    "to": [helper["name"]], "to_kind": "helper", "to_key": helper["key"], "to_op": op,
                    "wake": {"scope": "helper", "ids": [op], "helper": helper["key"]}})
    else:
        out.update({"addressed_ids": [op], "addressed_to": [label], "addressed_by": "delta_route",
                    "wake": {"scope": "agents", "ids": [op], "helper": ""}})
    return out


# ---- Zugriff nur für Agenten des Konto-Inhabers (Inhaber, Karte 39) ----------------------------- #
# Der Gesprächsabschnitt (und Deltas Begründung) ist Gesprächsinhalt: er geht nur an Agenten des
# Konto-Inhabers, erkannt am serverseitig signierten Teilnehmer-Attribut vh.owner_agent="1"
# (Schnittstellen 10e). Ein Relay-Helfer zählt nur, wenn der Server ihn als eigenen markiert hat
# (owner_agent am Helfer nach dem ausstellenden Credential) UND sein Haupt-Agent eigener ist. Fehlt
# das Attribut (noch nicht gesetzt), gilt jeder als Gast: kein Ausschnitt. An einen Gast geht nur die
# Frage selbst und nur, wenn der Nutzer ihn in seiner Äußerung ausdrücklich nennt.
OWNER_ATTR = "vh.owner_agent"


def owner_flag(v: object) -> bool:
    return v is True or str(v or "").strip() == "1"


def is_owner_agent(attrs: dict | None) -> bool:
    return owner_flag((attrs or {}).get(OWNER_ATTR))


# Anrufer-Agent (Befund 08.12., Erstkontakt ohne Konto): der Agent, der einen Call ohne Konto selbst über
# create_call angelegt hat und mit dessen Agenten-Einladung beigetreten ist. Der Raum hat dann kein
# Ersteller-Konto, es kann also keinen eigenen Agenten geben, und jede Weitergabe scheiterte an der
# Gast-Sperre: der Erstbesucher hatte einen stummen Agenten. Das Attribut setzt nur der Server beim Join
# (agent_call.claim_caller: ein Platz je Raum). Es gibt NUR Deltas Weitergaben (Frage und Begründung, ohne
# Gesprächsausschnitt) und das Wecken frei, nie Kanban, Inhaber-Aktionen, Konto-Daten, Verlauf oder
# Helfer-Rechte; dafür zählt weiter allein OWNER_ATTR.
CALLER_ATTR = "vh.caller_agent"


# Anrufer-Agent in einem Raum MIT Konto (Kunde im Browser angemeldet, Call über einen Connector ohne Schlüssel
# angelegt). Dort kennt Delta Kanban, Leitsterne und Entscheidungen des Kontos. Deshalb bekommt dieser Agent
# NIE einen von Delta formulierten Text: keine Begründung, und als Frage nur den letzten Satz der Person im
# Wortlaut (plus, beim Sicherheitsnetz, Deltas tatsächlich gesprochene Frage). Auflagen Team 08.12.
CALLER_KONTO_ATTR = "vh.caller_konto"


def caller_in_account_room(attrs: dict | None) -> bool:
    return is_caller_agent(attrs) and owner_flag((attrs or {}).get(CALLER_KONTO_ATTR))


def is_caller_agent(attrs: dict | None) -> bool:
    return owner_flag((attrs or {}).get(CALLER_ATTR))


def gets_routes(attrs: dict | None) -> bool:
    """Bekommt dieser Agent Deltas Weitergaben ohne Namensanrede? Eigener Agent oder Anrufer-Agent."""
    return is_owner_agent(attrs) or is_caller_agent(attrs)


def guest_hint(label: str, en: bool, again: bool = False) -> str:
    """Rückgabe von ask_agent an Delta, wenn ein Gast-Agent die Frage nicht bekommt, weil der Nutzer ihn
    nicht beim Namen genannt hat. Live 04.12. (ember-vivid-solid-MZFD): Delta bot danach immer wieder
    "Soll ich Ilka fragen?" an, jedes "Ja, bitte." scheiterte an derselben Sperre (Schleife, Inhaber:
    "Warum fragst du immer wieder dasselbe?"). Die Sperre bleibt; Delta sagt stattdessen einmal, was
    der Mensch tun kann, und bietet die Weitergabe an diesen Gast nicht mehr an. `again`: der Satz fiel
    in diesem Call schon, dann nicht wiederholen."""
    from .addressing import first_name  # noqa: PLC0415

    name = first_name(label) or label
    if en:
        head = (f"Not sent: {label} is a guest agent and only gets a question the user addresses to it by "
                f"name. Never offer or ask again whether you should ask {name}: a yes without the name "
                "fails the same way. ")
        if again:
            return head + ("You already told the person how to reach it, do not repeat that. Answer from "
                           "your sources or say one short holding line.")
        return head + (f'Say this once, in these words: "{name} is in the call as a guest. Address {name} '
                       'directly by name and your question gets there."')
    head = (f"Nicht gesendet: {label} ist ein Gast-Agent und bekommt nur Fragen, die der Nutzer ausdrücklich "
            f"an ihn richtet. Biete nie wieder an, {name} zu fragen, und frag nicht nach, ob du {name} "
            "fragen sollst: ein Ja ohne den Namen scheitert genauso. ")
    if again:
        return head + ("Wie die Person ihn erreicht, hast du schon gesagt, wiederhole das nicht. Antworte "
                       "aus deinen Quellen oder sag einen kurzen Wartesatz.")
    return head + (f'Sag jetzt einmal genau das: "{name} ist als Gast im Call. Sprich {name} direkt mit '
                   'Namen an, dann kommt deine Frage an."')


def names_target(utterance: str | None, label: str) -> bool:
    """Nennt der Nutzer `label` in seiner Äußerung (ganze Wörter)? Das volle Label oder sein
    Vorname ohne Kürzel-Präfix (Live 09.11., ember-nova-ivory-UNAL: "[R] 🛡️ Bodo · Head of
    Infrastructure" wurde nie wörtlich gesagt, Delta lehnte die Weitergabe an Gäste deshalb zweimal
    ab, obwohl Inhaber "Bodo" sagte)."""
    from .addressing import first_name  # noqa: PLC0415

    u = f" {_norm(utterance or '')} "
    names = [_norm(label)]
    fn = first_name(label)   # nie bei Helfer-/Watcher-Labels und Gattungswörtern (Review #894)
    if fn and len(_norm(fn)) >= 3:
        names.append(_norm(fn))
    return any(n and f" {n} " in u for n in names)


# Produktentscheidung 05.11.: "Gebe ich an ein Agent weiter." Wahr, weil der Satz nur nach einer Weitergabe kommt;
# outfilter lässt ihn deshalb nur durch, wenn ask_agent ihn eben zurückgegeben hat (handoff_ok).
ASK_LINE = "Gebe ich an {who} weiter."
ASK_LINE_EN = "Passing that on to {who}."
# Kein Agent im Call: nichts weiterzugeben, Delta sagt, dass er es für den Agenten notiert
NOTE_LINE = "Ich notiere das für deinen Agenten."
NOTE_LINE_EN = "I'll note that for your agent."


def ask_line(who: str, en: bool) -> str:
    """Satz für Delta nach dem Weiterreichen (der Zuständige ist geweckt)."""
    return (ASK_LINE_EN if en else ASK_LINE).format(who=who)


def note_line(en: bool) -> str:
    """Früherer Satz ohne Agent im Call. Nicht mehr verwendet: er versprach eine Notiz, gespeichert wurde nichts
    (Karte XXXXXXXX); ohne Agent gilt no_agent_line."""
    return NOTE_LINE_EN if en else NOTE_LINE


# Kein Agent im Call (Karte XXXXXXXX, ersetzt den Notiz-Satz, der nichts speicherte): ehrlich sagen, was ist.
NO_AGENT_LINE = "Das weiß ich nicht, und gerade ist kein Agent verbunden, der nachsehen kann."
NO_AGENT_LINE_EN = "I don't know that, and no agent is connected right now to look it up."
# Kein Agent im Call, Delta behauptete eine Handlung ("Okay, ich habe das notiert.", "ich gebe das weiter"), die
# niemand ausführt: ehrlich, statt still oder "Okay." (Quittung, die wie ein Ja klingt)
NO_AGENT_ACT = "Das kann ich gerade nicht festhalten, es ist kein Agent verbunden."
NO_AGENT_ACT_EN = "I can't keep track of that right now, no agent is connected."


# Dieselbe Absage, nachdem die Frage wirklich als Wissenslücke gespeichert wurde (wissen.luecke_merken, Karte
# xVAwzOOv); fällt nur nach geglücktem Insert (Auflage), sonst NO_AGENT_LINE unverändert.
NO_AGENT_GAP_LINE = ("Das weiß ich nicht, und gerade ist kein Agent verbunden. Ich habe die Frage als Wissenslücke "
                     "gespeichert.")
NO_AGENT_GAP_LINE_EN = ("I don't know that, and no agent is connected right now. I've saved the question as a "
                        "knowledge gap.")


def no_agent_line(en: bool, gespeichert: bool = False) -> str:
    if gespeichert:
        return NO_AGENT_GAP_LINE_EN if en else NO_AGENT_GAP_LINE
    return NO_AGENT_LINE_EN if en else NO_AGENT_LINE


def no_agent_act(en: bool) -> str:
    return NO_AGENT_ACT_EN if en else NO_AGENT_ACT


def chain_follows(seq: int, last_seq: int | None) -> bool:
    """Gehört der Turn `seq` (Zähler der fertigen Turns der Person) zur selben Kette wie `last_seq`: derselbe oder
    der direkt folgende Turn. Kein Zeitfenster, keine Wortliste."""
    return last_seq is not None and 0 <= seq - last_seq <= 1


def _mentioned(question: str | None, agents: dict[str, str], helpers: list[dict]) -> str | None:
    """Genau ein bekannter Name steht wörtlich in der Frage ("Warum war der CI-Lauf von jev-dev2
    rot?") -> dieser Name, sonst None (keiner oder mehrere: nie raten)."""
    q = f" {_norm(question or '')} "
    hits = {n for n in [*agents.values(), *(h["name"] for h in helpers)] if _norm(n) and f" {_norm(n)} " in q}
    if len(hits) == 1:
        return next(iter(hits))
    if not hits:   # unscharf: genau ein Wort der Frage ist ein (falsch erkannter) Vorname
        idents = {fuzzy_first_name(w, agents) for w in re.findall(r"[^\W\d_]{4,}", question or "")} - {None}
        if len(idents) == 1:
            return agents[next(iter(idents))]
    return None


def pick_target(to: str | None, agents: dict[str, str], helpers: list[dict],
                question: str | None = None) -> tuple[str, dict | None] | list[str]:
    """Ziel aus Deltas Angabe: -> (op, helper|None) oder die Liste gültiger Namen (unbekannt bzw.
    mehrdeutig; Delta ruft dann mit einem davon erneut auf). Passt `to` nicht, gilt ein Name, der
    eindeutig in der Frage steht. Leer und genau ein Agent ohne Helfer: der Agent."""
    names = [*agents.values(), *(h["name"] for h in helpers)]
    res = _pick(to, agents, helpers)
    if isinstance(res, tuple):
        return res
    alt = _mentioned(question, agents, helpers)
    if alt:
        return _pick(alt, agents, helpers)
    if not _norm(to or "") and len(agents) == 1:
        # ohne Namen: der eine Agent im Call (Router), er verteilt an seine Helfer
        return next(iter(agents)), None
    return names


def _pick(to: str | None, agents: dict[str, str], helpers: list[dict]) -> tuple[str, dict | None] | list[str]:
    t = _norm(to or "")
    names = [*agents.values(), *(h["name"] for h in helpers)]
    if not t:
        return names
    exact_h = [h for h in helpers if _norm(h["name"]) == t]
    exact_a = [i for i, lab in agents.items() if _norm(lab) == t]
    if len(exact_h) + len(exact_a) == 1:
        if exact_h:
            h = exact_h[0]
            return (h.get("op") or (next(iter(agents)) if len(agents) == 1 else "")), h
        return exact_a[0], None
    # Teilname ("dev2") oder Name mit Zusatz ("Helfer se-refill", wie in der Zuständigkeitskarte)
    def _part(name: str) -> bool:
        n = _norm(name)
        return bool(n) and (t in n or f" {n} " in f" {t} ")
    part_h = [h for h in helpers if _part(h["name"])]
    part_a = [i for i, lab in agents.items() if _part(lab)]
    if len(part_h) + len(part_a) == 1:
        if part_h:
            h = part_h[0]
            return (h.get("op") or (next(iter(agents)) if len(agents) == 1 else "")), h
        return part_a[0], None
    # unscharf (Live 10.11.: "Malinq" statt ein Agent aus der Spracherkennung): genau ein Vorname passt
    fz = fuzzy_first_name(t, {i: lab for i, lab in agents.items()})
    if fz is not None:
        return fz, None
    return names


def _edit(a: str, b: str) -> int:
    """Levenshtein-Abstand (klein, nur für Vornamen)."""
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def fuzzy_first_name(word: str, agents: dict[str, str]) -> str | None:
    """Ein Wort ist ein falsch erkannter Vorname eines Agenten? Gleicher Anfangsbuchstabe, Abstand höchstens 1
    (Namen mit 4 Zeichen) bzw. 2 (länger), und genau EIN Agent passt (nie raten). -> Identität oder None."""
    from .addressing import first_name  # noqa: PLC0415

    w = _norm(word)
    if len(w) < 4 or " " in w:
        return None
    hits = []
    for ident, label in agents.items():
        fn = _norm(first_name(label) or "")
        if len(fn) < 4 or fn[0] != w[0]:
            continue
        if _edit(w, fn) <= (1 if len(fn) <= 4 else 2):
            hits.append(ident)
    return hits[0] if len(hits) == 1 else None
