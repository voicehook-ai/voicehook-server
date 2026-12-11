"""Wer ist angesprochen? Deterministisch, ohne Modellurteil (Produktentscheidung 10.10.2026).

Gesprächsregeln mit mehreren Agenten: nur der Angesprochene antwortet. Ein Satz spricht X
an, wenn X (Label/Name eines Teilnehmers oder Delta) als Anrede vorkommt:
  * am Satzanfang, optional nach einer Grußformel ("Hey opencode, ..."), oder
  * mit Komma/Doppelpunkt direkt danach ("ok, Promo-Agent: ...") oder
  * am Satzende nach einem Komma ("kannst du das machen, opencode?").
Wortgrenzen, Groß/Klein egal, Bindestriche/Leerzeichen in Labels austauschbar
("Promo-Agent" = "promo agent"). Haben zwei Teilnehmer gleiche oder ähnliche Namen
(gleich nach Normalisierung oder einer ist Präfix des anderen), wird für beide nichts
geraten: sie zählen nie als angesprochen.

Delta ist immer ein Adressat, mit Aliasen, wie STT ihn schreibt (EN "Data", "Della",
"Delter"; "Delta's", "Delta-"). Die Aliase zählen nur in Anrede-Position (oben), also
nie "data" mitten im Satz.

Schnittstelle (auch für den Worker, Delta-Reaktion):
    addressed(text, names) -> {"to": [Namen in Reihenfolge], "delta": bool}
    names: Iterable der Anzeigenamen/Labels aller Teilnehmer außer Delta (Agenten und
    Menschen); Delta wird immer mitgeprüft.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterable

DELTA = "Delta"
DELTA_ALIASES = ("delta", "data", "delter", "della", "dälta", "delta's", "deltas")
# Live 21.10. (Inhaber: "Delta direkt ansprechen funktioniert nie"): STT schreibt das Komma vor
# der Anrede am Satzende oft nicht ("was ist offen Delta?"). Am Satzende zählt Delta deshalb
# auch ohne Komma, nur mit diesen eindeutigen Formen ("data" am Ende ist meist das Wort).
DELTA_END_ALIASES = ("delta", "delter", "dälta", "della")
_DELTA_END = re.compile(r"(?<![\w])(?:" + "|".join(DELTA_END_ALIASES) + r")\W*$", re.IGNORECASE)
# Rollenwörter für den Haupt-Agenten (Produktentscheidung 21.10.: "Router, siehst du Deltas Output?" ->
# Delta antwortete "gehört nicht zum Thema"). Spricht der Nutzer den Router/Operator an,
# schweigt Delta; gemeint ist der Haupt-Agent, auch wenn sein Label anders lautet.
ROLE_ALIASES = ("router", "operator")
_GREETING = r"(?:hey|hi|hallo|hello|ok|okay|also|so|und|and|na|yo|ja|yes|nein|no|bitte|please)"
_SENT = re.compile(r"(?<=[.!?])\s+")


def norm(name: str) -> str:
    """Vergleichsform: nur Buchstaben/Ziffern, klein."""
    return re.sub(r"[\W_]+", "", (name or "").lower())


def _alias_rx(alias: str) -> str:
    parts = [re.escape(p) for p in re.split(r"[\W_]+", alias.lower()) if p]
    return r"[\s\-_]*".join(parts)


def _pattern(alias: str) -> re.Pattern[str]:
    a = _alias_rx(alias)
    return re.compile(
        rf"(?:^\W*(?:{_GREETING}\W+)?(?:{a})(?![\w])"          # Satzanfang (ggf. nach Gruß)
        rf"|(?<![\w])(?:{a})\s*[,:]"                          # Name, ... / Name: ...
        rf"|,\s*(?:{a})\W*$)",                                # ..., Name?
        re.IGNORECASE)


def _distinct(names: Iterable[str]) -> list[str]:
    """Eindeutige Namen; doppelte oder ähnliche (gleich oder Präfix nach norm) fallen alle
    weg, ebenso ein Teilnehmer, der wie Delta heißt: dann wird nichts geraten."""
    seen: dict[str, str] = {}
    count: dict[str, int] = {}
    for n in names:
        n = (n or "").strip()
        k = norm(n)
        if not k:
            continue
        count[k] = count.get(k, 0) + 1
        seen.setdefault(k, n)
    keys = list(seen)
    bad = {k for k in keys if count[k] > 1}
    bad |= {a for a in keys for b in keys if a != b and (a.startswith(b) or b.startswith(a))}
    bad |= {k for k in keys if k in {norm(x) for x in DELTA_ALIASES}}
    return [seen[k] for k in keys if k not in bad]


def addressed(text: str, names: Iterable[str] = ()) -> dict:
    """{"to": [...], "delta": bool} für einen Satz/Turn (mehrere Sätze: jeder zählt)."""
    text = (text or "").strip()
    if not text:
        return {"to": [], "delta": False}
    sentences = [s for s in _SENT.split(text) if s.strip()]
    to: list[str] = []
    cands = [(n, [n]) for n in _distinct(names)] + [(DELTA, list(DELTA_ALIASES) + ["delta-"])]
    hits: list[tuple[int, int, str]] = []
    for name, aliases in cands:
        best = None
        for s_i, sent in enumerate(sentences):
            for al in aliases:
                m = _pattern(al.rstrip("-")).search(sent)
                if m and (best is None or (s_i, m.start()) < best):
                    best = (s_i, m.start())
            if best is not None:
                break
        if best is not None:
            hits.append((best[0], best[1], name))
    if not any(n == DELTA for _i, _p, n in hits):
        for s_i, sent in enumerate(sentences):
            m = _DELTA_END.search(sent)
            if m:
                hits.append((s_i, m.start(), DELTA))
                break
    for _i, _p, name in sorted(hits):
        if name not in to:
            to.append(name)
    return {"to": to, "delta": DELTA in to}


def addresses_role(text: str) -> bool:
    """Spricht der Satz den Router/Operator mit seinem Rollenwort an (Anrede-Position wie bei
    Namen)? Delta zählt nie als Rolle."""
    text = (text or "").strip()
    if not text:
        return False
    return any(_pattern(al).search(sent) for sent in _SENT.split(text) for al in ROLE_ALIASES)


def roster(participants: Iterable, *, extra: dict | None = None) -> dict:
    """Namen aller Teilnehmer für `addressed`, ohne Delta (LiveKit kind AGENT):
    {"agents": {identity: Label}, "humans": [Namen]}. Agenten: vh.name (Chip-Label), sonst
    LK-Name/Identität. Menschen: eigener Name; ohne eigenen Namen der vh.user eines Agenten,
    nur wenn genau ein Mensch da ist. `extra`: zusätzliche Agenten {identity: Label} (die
    eigene Session sieht sich nicht in remote_participants)."""
    from .humans import is_human  # noqa: PLC0415
    from .participants import human_name, operator_name  # noqa: PLC0415

    agents: dict[str, str] = dict(extra or {})
    humans: list[str] = []
    unnamed = 0
    users: set[str] = set()
    for p in participants:
        ident = getattr(p, "identity", "") or ""
        attrs = dict(getattr(p, "attributes", None) or {})
        kind = getattr(p, "kind", None)
        with contextlib.suppress(TypeError, ValueError):
            kind = int(kind)
        if attrs.get("vh.role") == "agent":
            agents[ident] = str(attrs.get("vh.name") or "").strip() or operator_name(p)
            if attrs.get("vh.user"):
                users.add(str(attrs["vh.user"]).strip())
        elif is_human(ident, kind, attrs):
            nm = human_name(p) if attrs.get("vh.name") or getattr(p, "name", "") not in ("", ident) else None
            if nm:
                humans.append(nm)
            else:
                unnamed += 1
    if not humans and unnamed == 1 and len(users) == 1:
        humans.append(next(iter(users)))
    return {"agents": agents, "humans": humans}


def human_addressed(text: str, humans: Iterable[str]) -> str | None:
    """Spricht der Satz einen Menschen im Raum an? Nur echte Anrede: der Name (oder sein Vorname) am
    Satzanfang, höchstens nach einem Gruß, und direkt danach Komma, Doppelpunkt oder Gedankenstrich
    (die Pause, die STT als Satzzeichen schreibt). Erwähnung ("Anna hat mir gestern ...") zählt nie
    (Review #1139 B2). -> Name oder None."""
    names = _distinct(humans)
    for sent in _SENT.split((text or "").strip()):
        for h in names:
            parts = _words(h)
            for al in [h] + ([parts[0]] if len(parts) > 1 else []):
                if re.match(rf"^\W*(?:{_GREETING}\W+)?(?:{_alias_rx(al)})\s*[,:;–—-]", sent, re.IGNORECASE):
                    return h
    return None


def names_of(r: dict) -> list[str]:
    return list(r["agents"].values()) + list(r["humans"])


# ----- Adressat je Nutzer-Turn für ALLE Agenten (Produktentscheidung 20.10.2026) ---------------------
# Erster echter Zwei-Agenten-Test (Claude Code + Copilot im Solo-Call): "Agents wissen nicht,
# wann sie nicht zuständig sind" ("du sollst rausgehen, es ist fertig" an Copilot, Aufträge an
# Claude Code). Jetzt entscheidet der Worker EINMAL je Turn und schreibt das Ergebnis in die
# Transkript-Nachricht (addressed_ids/addressed_to/addressed_by), jede Bridge-Session liest
# daraus ihr addressed_to_you. Reihenfolge:
#   1. Name in Anrede-Position (addressed), mit STT-Varianten ("Cloud Code", "Co-Pilot") und
#      dem ersten Wort eines Labels, wenn eindeutig ("Claude" für "Claude Code")
#   2. Name irgendwo im Turn ("ich glaube Copilot ist fertig")
#   3. Folge-Kontext: der zuletzt angesprochene oder zuletzt sprechende Agent, höchstens
#      followup_s() her ("mach weiter", "du sollst rausgehen")
#   4. sonst alle Agenten (addressed_by "all")
# Ein angesprochener Mensch ("Anna, was meinst du?") ohne Agent: kein Agent ist gemeint.

FOLLOWUP_S = 90.0  # Env VH_ADDRESS_FOLLOWUP_S

# STT-Varianten bekannter Agenten-Namen (Wort -> Schreibweisen der Spracherkennung)
ASR_VARIANTS: dict[str, tuple[str, ...]] = {
    "claude": ("cloud", "claud", "klaud", "klaude", "clod", "klod", "clawed", "clout"),
    "copilot": ("co-pilot", "co pilot", "kopilot", "ko-pilot", "copy lot", "copilote", "co-pilote"),
    "codex": ("codecs", "kodex", "code x", "kodecs"),
    "opencode": ("open code", "open-code", "openkode"),
    "deepseek": ("deep seek", "deep-seek", "deepsik", "deep sick"),
    "gemini": ("jemini", "gemeni", "gemini's"),
    "cursor": ("kursor", "curser"),
    "chatgpt": ("chat gpt", "chat-gpt", "tschatt gpt"),
}


def followup_s() -> float:
    import os  # noqa: PLC0415

    try:
        v = float(os.environ.get("VH_ADDRESS_FOLLOWUP_S", "") or FOLLOWUP_S)
    except ValueError:
        return FOLLOWUP_S
    return v if v > 0 else FOLLOWUP_S


def _words(label: str) -> list[str]:
    return [w for w in re.split(r"[\s\-_]+", (label or "").strip()) if w]


def label_aliases(label: str) -> list[str]:
    """Schreibweisen, unter denen `label` gemeint ist: das Label selbst, jedes bekannte Wort
    durch seine STT-Varianten ersetzt ("Claude Code" -> "Cloud Code", "Klaud Code")."""
    words = _words(label)
    out = [label]
    for i, w in enumerate(words):
        for v in ASR_VARIANTS.get(norm(w), ()):
            out.append(" ".join(words[:i] + [v] + words[i + 1:]))
    if norm(label) in ASR_VARIANTS and len(words) == 1:
        out.extend(ASR_VARIANTS[norm(label)])
    seen, uniq = set(), []
    for a in out:  # gleiche Buchstaben, andere Trennung ("Co-Pilot" vs "Copilot") bleibt: eigenes Muster
        k = " ".join(a.lower().split())
        if norm(a) and k not in seen:
            seen.add(k)
            uniq.append(a)
    return uniq


def first_word_aliases(labels: Iterable[str]) -> dict[str, list[str]]:
    """{label: [erstes Wort (+ STT-Varianten)]} nur für Labels mit mehreren Wörtern, deren
    erstes Wort (mind. 4 Zeichen) kein anderes Label teilt ("Claude" für "Claude Code", nicht
    bei "Claude Code" + "Claude Desktop")."""
    labels = [x for x in labels if x]
    firsts: dict[str, list[str]] = {}
    first_of: dict[str, str] = {}
    for lb in labels:
        fn = first_name(lb)
        if fn and len(norm(fn)) >= 4:
            firsts.setdefault(norm(fn), []).append(lb)
            first_of[lb] = fn
    out: dict[str, list[str]] = {}
    for k, lbs in firsts.items():
        if len(lbs) == 1 and not any(norm(x) == k for x in labels):
            out[lbs[0]] = [first_of[lbs[0]], *ASR_VARIANTS.get(k, ())]
    return out


# Gattungswörter, nie ein Vorname (Review #894): "devbox: general-purpose 2da3", "Session Watcher".
# Produktnamen wie "Claude" ("Claude, deploy das" -> Claude Code) und "Router" bleiben ansprechbar
# (test_addressee_two_agents).
_GENERIC_FIRST = {"devbox", "session", "sessions", "agent", "agents", "helper", "helfer", "delta",
                  "general", "watcher"}


def first_name(label: str) -> str | None:
    """Vorname eines Agenten-Labels für Anrede und Gast-Schutz, sonst None. Nie bei Helfer-Labels
    ("<Rechner>: <Session>", nur das volle Label zählt), Watcher-Labels und Gattungswörtern."""
    lb = label or ""
    if ": " in lb or "watcher" in lb.casefold():
        return None
    ws = _name_words(lb)
    if len(ws) < 2 or ws[0].casefold() in _GENERIC_FIRST:
        return None
    return ws[0]


def _name_words(label: str) -> list[str]:
    """Wörter eines Labels ohne vorangestellte Kürzel und Zeichen ohne Buchstaben ("[R] 🛡️ Bodo ·
    Head of Infrastructure" -> ["Bodo", "Head", "of", "Infrastructure"]). Live 09.11.: Heads mit
    solchem Präfix waren mit ihrem Vornamen nicht ansprechbar (erstes Wort "[R]")."""
    ws = [w for w in _words(label) if re.search(r"[^\W\d_]", w)]
    while ws and re.fullmatch(r"\[[^\]]{1,4}\]", ws[0]):
        ws = ws[1:]
    return [w.strip("·:,.()[]") for w in ws if w.strip("·:,.()[]")]


def _mention_rx(alias: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w])(?:{_alias_rx(alias)})(?![\w])", re.IGNORECASE)


class AddressContext:
    """Folge-Kontext eines Raums: zuletzt angesprochene bzw. zuletzt sprechende Agenten.
    Je Worker-Prozess eine Instanz (CONTEXT, wie solo/lang: ein Job = ein Prozess)."""

    def __init__(self) -> None:
        self.ids: list[str] = []
        self.at: float = 0.0
        self.noted_at: float = 0.0   # Mensch hat zuletzt einen Agenten angesprochen
        self.delta_at: float = 0.0   # Mensch hat zuletzt Delta angesprochen
        self._turns: dict[str, dict] = {}
        self._seg_text: dict[str, str] = {}   # Zeilen-id -> zuletzt gesehener Text (fresh_part)

    def reset(self) -> None:
        self.__init__()

    def note(self, ids: Iterable[str], now: float) -> None:
        ids = [i for i in ids if i]
        if ids:
            self.ids, self.at, self.noted_at = ids, now, now

    def delta(self, now: float) -> None:
        """Mensch spricht Delta direkt an (Live 28.10., prime-lumen: Smalltalk mit Delta, die
        Folgesätze ohne Namen gingen 10-40 s an den Router, weil der kurz vorher gesprochen
        hatte): der Faden gehört Delta, bis der Mensch wieder einen Agenten anspricht."""
        self.delta_at = now

    def spoke(self, ident: str | None, now: float) -> None:
        """Ein Agent hat gesprochen (operator.say): Folge-Turns gehen an ihn."""
        if ident:
            self.ids, self.at = [ident], now

    def followup(self, agents: dict[str, str], now: float) -> list[str]:
        if _delta_hub_on():
            # Knotenpunkt (Produktentscheidung 06.11.: "alles über Delta", lumen-flux-calm-UAYB: Sätze ohne Namen
            # gingen per Kontext an 5 Agenten, Delta sagte nur Wartesätze, der Filter verwarf sie):
            # ohne Namen gehört der Satz immer Delta, Agenten nur bei Anrede beim Namen.
            return []
        if not self.ids or now - self.at > followup_s():
            return []
        if self.delta_at > self.noted_at and now - self.delta_at <= followup_s():
            return []   # Faden mit Delta: auch wenn der Agent inzwischen gesprochen hat
        return [i for i in self.ids if i in agents]

    def fresh_part(self, seg: str | None, text: str) -> str:
        """Neuer Teil einer gehaltenen Zeile (Karte GVFBY8HM, Team 09.11., ember-nova-ivory-UNAL):
        Im Halte-Modus schickt der Worker dieselbe Zeile (gleiche id) mit wachsendem Text erneut als
        final. Die Anrede darf nur der NEUE Teil bestimmen, sonst weckt ein früher genannter Name bei
        jedem weiteren Stück erneut. Gleicher Text (dieselbe Fassung an mehrere Empfänger) und eine
        neue Zeile: der ganze Text. Kein Zeitfenster, nur der Inhalt."""
        if not seg:
            return text
        prev = self._seg_text.get(seg)
        self._seg_text[seg] = text
        if len(self._seg_text) > 400:
            self._seg_text = {seg: text}
        if prev is None or prev == text or not text.startswith(prev):
            return text
        return text[len(prev):].lstrip(" ,.;:-")

    def remember(self, key: str, result: dict) -> None:
        if len(self._turns) > 200:
            self._turns.clear()
        self._turns[key] = result

    def recall(self, key: str) -> dict | None:
        return self._turns.get(key)


def _delta_hub_on() -> bool:
    import os  # noqa: PLC0415

    return os.environ.get("VOICEHOOK_DELTA_HUB", "").strip().lower() in ("1", "true", "on", "yes")


CONTEXT = AddressContext()


def resolve(text: str, agents: dict[str, str], humans: Iterable[str] = (), *,
            ctx: AddressContext | None = None, now: float | None = None,
            routed: bool = False) -> dict:
    """Adressat eines Nutzer-Turns für alle Agenten. agents = {identity: Label}.
    -> {"to": [Labels/Namen inkl. "Delta"], "ids": [Agent-Identitäten], "delta": bool,
        "by": "name"|"mention"|"context"|"all"|"human"|"delta"}.
    `routed`: Auftrag an Delta (delta_turn.routed_to_agent), dann gehört er dem Agenten aus
    dem Folge-Kontext, sonst allen. Aktualisiert `ctx` (angesprochene Agenten)."""
    import time as _time  # noqa: PLC0415

    ctx = ctx if ctx is not None else CONTEXT
    now = _time.monotonic() if now is None else now
    humans = [h for h in humans if h]
    to, by, delta = _named(text, agents, humans)
    by_label = {lb: i for i, lb in agents.items()}
    ids = [by_label[n] for n in to if n in by_label]
    if delta and not ids:
        to = [DELTA] + to
    elif delta:
        to = to + [DELTA]
    hub = _delta_hub_on()
    if ids:
        ctx.note(ids, now)
        if hub and not delta:
            # Knotenpunkt (Produktentscheidung 06.11.: "Delta muss mir immer antworten ... die Nachrichten mit dem
            # Namen gehen zusätzlich direkt an den Agent"): Agent geweckt UND Delta antwortet
            return {"to": to + [DELTA], "ids": ids, "delta": True, "by": by}
        return {"to": to, "ids": ids, "delta": delta, "by": by}
    if to and not routed and (delta or any(n in humans for n in to)):
        return {"to": to, "ids": [], "delta": delta, "by": "delta" if delta else "human"}
    if hub and not routed:
        # ohne Namen: nur Delta; er leitet selbst weiter (ask_agent), kein Wecken aller Agenten
        return {"to": [DELTA], "ids": [], "delta": True, "by": "delta"}
    # 3. Folge-Kontext, 4. alle
    ids = ctx.followup(agents, now)
    if ids:
        ctx.note(ids, now)
        by = "context"
    else:
        ids = list(agents)
        by = "all"
    out_to = ([DELTA] if delta else []) + [agents[i] for i in ids]
    return {"to": out_to, "ids": ids, "delta": delta, "by": by}


def named_agents(text: str, agents: dict[str, str], humans: Iterable[str] = ()) -> dict:
    """Schritte 1 und 2 von resolve() ohne Folge-Kontext und ohne Seiteneffekt: welche Agenten
    nennt der Turn beim Namen (Anrede, "name") oder erwähnt ihn ("mention")?
    -> {"ids": [Identitäten], "by": "name"|"mention"|None}. Delta zählt hier nie mit."""
    humans = [h for h in humans if h]
    to, by, _delta = _named(text, agents, humans)
    by_label = {lb: i for i, lb in agents.items()}
    ids = [by_label[n] for n in to if n in by_label]
    return {"ids": ids, "by": by if ids else None}


def _named(text: str, agents: dict[str, str], humans: list[str]) -> tuple[list[str], str, bool]:
    """(Namen in Reihenfolge, "name"|"mention", Delta angesprochen) für resolve/named_agents."""
    labels = list(agents.values())
    by_label = {lb: i for i, lb in agents.items()}
    firsts = first_word_aliases(labels)
    cand: dict[str, list[str]] = {lb: label_aliases(lb) + firsts.get(lb, []) for lb in _distinct(labels + humans)
                                  if lb in by_label}
    for h in _distinct(labels + humans):
        if h in humans:
            cand[h] = [h]
    # 1. Anrede-Position: addressed() je Alias, Treffer auf das Label abbilden
    a = addressed(text, [])  # Delta
    hits: list[tuple[int, str]] = []
    for name, aliases in cand.items():
        best = None
        for al in aliases:
            r = addressed(text, [al])
            if norm(al) in {norm(x) for x in r["to"]}:
                pos = (text.lower().find(al.lower().split()[0]) if al else 0)
                best = pos if best is None else min(best, pos)
        if best is not None:
            hits.append((best if best >= 0 else 0, name))
    to = [n for _p, n in sorted(hits)]
    by = "name"
    if not to:  # 2. Erwähnung irgendwo
        ment = []
        for name in cand:  # ohne STT-Varianten: "Cloud" mitten im Satz ist meist die Cloud
            aliases = [name] + ([_words(name)[0]] if name in firsts else [])
            pos = [m.start() for al in aliases for m in [_mention_rx(al).search(text)] if m]
            if pos:
                ment.append((min(pos), name))
        to = [n for _p, n in sorted(ment)]
        by = "mention"
    return to, by, a["delta"]


# ----- Gezieltes Wecken (Router-Wunsch 22.10.2026, Tokens sparen) ----------------------
# Jeder Nutzer-Final an die Agenten trägt "wake": wen der Turn wecken soll. Die CLI
# (voicehook-agent) weckt nur diese Sessions, alle anderen bekommen den Satz höchstens als
# Info (kein LLM-Lauf). Ohne Feld (alter Server): Verhalten wie bisher.
#   scope "helper": genau die Helfer-Session `helper` (Relay-Schlüssel "<Label>: <from>");
#                   ids = [Haupt-Agent, dessen Relay den Helfer bedient], der nur weiterreicht
#   scope "agents": die namentlich/erwähnten bzw. aus dem Folge-Kontext gemeinten Agenten (ids),
#                   keine Helfer
#   scope "main":   niemand genannt: nur die Haupt-Sessions der Agenten im Raum (ids), keine Helfer
#   scope "none":   Delta oder ein Mensch ist gemeint, mehrdeutige Helfer-Anrede: niemand
WAKE_SCOPES = ("helper", "agents", "main", "none")


def wake_fields(res: dict) -> dict:
    """{"wake": {"scope", "ids", "helper"}} für ein Ergebnis von resolve() bzw. der
    Helfer-Anrede (to_kind/to_key/to_op). Nur Identitäten und Relay-Schlüssel, kein Text."""
    kind = res.get("to_kind")
    if kind == "helper":
        op = str(res.get("to_op") or "")
        return {"wake": {"scope": "helper", "ids": [op] if op else [],
                         "helper": str(res.get("to_key") or "")}}
    if kind == "helper_ambiguous":
        return {"wake": {"scope": "none", "ids": [], "helper": ""}}
    ids = [str(i) for i in (res.get("ids") or []) if i]
    by = res.get("by")
    if not ids:
        scope = "none"
    elif by == "all":
        scope = "main"
    else:
        scope = "agents"
    return {"wake": {"scope": scope, "ids": ids, "helper": ""}}


# ----- Datenkanal-Weiche (voicehook, Inhaber P1, 22.10.2026) ----------------------------
# Eine Session, die als reiner DATENKANAL beigetreten ist (Bridge/MCP join data_channel=true,
# CLI --data-channel), soll NICHT bei jedem Nutzer-Turn geweckt werden (kostet Claude-Plan,
# lenkt ab). Sie wird nur geweckt, wenn der Turn ausdrücklich an sie gerichtet ist: ihre id
# steht in addressed_ids (bzw. wake.ids bei scope agents/main) UND der Turn spricht sie beim
# Namen an / erwähnt sie (addressed_by name|mention) ODER Delta hat ihn an sie geroutet
# (routed_by_delta). Breite Turns (addressed_by all = an alle, oder ein passiver Folge-Kontext)
# wecken NICHT; sie bleiben als Kontext lesbar (since_last). Eigene decision/helper_decision
# laufen nie durch diese Weiche, sie wecken immer. Konservativ: fehlt die Adressierung ganz
# (alter Worker), gilt "nicht für mich", nie "wecken".
_DC_WAKE_BY = frozenset({"name", "mention"})


def wakes_data_channel(payload: dict | None, identity: str) -> bool:
    """True, wenn ein Datenkanal-Nutzer-Turn diese `identity` wecken soll. Gespiegelt zur CLI
    (voicehook_agent.relay.wakes_data_channel). Nur Metadaten, kein Text."""
    p = payload or {}
    if not identity:
        return False
    ids = p.get("addressed_ids")
    wake = p.get("wake") if isinstance(p.get("wake"), dict) else None
    wake_ids = [str(i) for i in (wake.get("ids") or [])] if wake else []
    targeted = (isinstance(ids, list) and identity in {str(i) for i in ids}) \
        or (wake is not None and wake.get("scope") in ("agents", "main") and identity in wake_ids)
    if not targeted:
        return False
    if p.get("routed_by_delta"):
        return True
    by = str(p.get("addressed_by") or "")
    # genannt/erwähnt weckt; all/context (passiver Folge-Kontext) und fehlendes addressed_by
    # (ohne routed_by_delta) wecken NICHT.
    return by in _DC_WAKE_BY


# ----- Anrede an einen Helfer (Produktentscheidung 21.10.2026, Frage 34) ----------------------------
# Helfer-Sessions (Relay-Token, helper_name = `from`, z. B. "Steuern", "Lager-Box") sind keine
# Teilnehmer, der Mensch spricht sie aber beim Namen an: "Steuern, schick mir die Belege".
# Deterministisch, ohne Modellurteil. Ein Helfer ist gemeint, wenn sein Name als Anrede steht:
#   * am Satzanfang mit Komma/Doppelpunkt/Ausrufezeichen danach ("Steuern, ..."),
#   * nach einer Grußformel am Satzanfang ("Hey Lager-Box mach ..."),
#   * als ganzer Satz ("Steuern."), oder
#   * als Vokativ am Satzende ("..., Steuern?").
# Strenger als bei Agenten (kein "Name," mitten im Satz, kein nackter Satzanfang): Helfer
# heißen oft wie Alltagswörter ("Steuern sind fällig" meint keinen Helfer). Groß/Klein egal,
# Leerzeichen/Bindestrich/Punkt zwischen den Buchstaben beliebig ("Lager Box", "LagerBox",
# "voice hook dev" für "voicehook-dev"). Passen zwei Helfer, wird nie geraten (ambiguous).
# Helfer, deren Name einem Agenten, Menschen oder Delta gleicht (gleich oder Präfix nach
# norm), zählen nie: dort gilt die Agenten-Anrede.
HELPER_NAME_MIN = 3     # Zeichen nach norm
HELPER_NAME_MAX = 40    # wie bridge_routes.RELAY_FROM_MAX


def _helper_alias_rx(name: str) -> str:
    return r"[\s\-_.']*".join(re.escape(c) for c in norm(name))


# Zwischenstand: nur echte Grüße (nicht "also"/"und"/"so": "Also Steuern sind ..." ist keine Anrede)
_HAIL = r"(?:hey|hi|hallo|hello|yo|moin|servus)"


def _helper_pattern(name: str, partial: bool = False) -> re.Pattern[str]:
    a = _helper_alias_rx(name)
    if partial:   # Zwischenstand (Live-Interim): nur Anreden, die nachher nicht kippen können
        return re.compile(
            rf"(?:^\W*(?:{a})\s*[,:!]"                           # Steuern, ...
            rf"|^\W*{_HAIL}\W+(?:{a})(?![\w])\W*\s+\w)",        # Hey Lager-Box mach ...
            re.IGNORECASE)
    return re.compile(
        rf"(?:^\W*(?:{a})\s*[,:!]"                               # Steuern, ...
        rf"|^\W*{_GREETING}\W+(?:{a})(?![\w])"                   # Hey Lager-Box ...
        rf"|^\W*(?:{a})\W*$"                                     # Steuern.
        rf"|,\s*(?:{a})\W*$)",                                   # ..., Steuern?
        re.IGNORECASE)


def _related(a: str, b: str) -> bool:
    return a == b or a.startswith(b) or b.startswith(a)


def helper_names(helpers: Iterable[str], others: Iterable[str] = ()) -> list[str]:
    """Ansprechbare Helfer-Namen: eindeutig nach norm (gleiches norm = ein Helfer), Länge
    HELPER_NAME_MIN..HELPER_NAME_MAX, nie gleich/Präfix eines Agenten, Menschen oder Delta."""
    taken = [norm(x) for x in [*others, *DELTA_ALIASES] if norm(x)]
    out: dict[str, str] = {}
    for h in helpers:
        h = " ".join(str(h or "").split())
        k = norm(h)
        if not (HELPER_NAME_MIN <= len(k) <= HELPER_NAME_MAX) or len(h) > HELPER_NAME_MAX:
            continue
        if any(_related(k, t) for t in taken):
            continue
        out.setdefault(k, h)
    return list(out.values())


def helper_addressed(text: str, helpers: Iterable[str], others: Iterable[str] = (), *,
                     partial: bool = False) -> dict:
    """Ist ein Helfer angesprochen? -> {"to": [Name]} (genau einer), {"ambiguous": [A, B, ...]}
    (mehrere passen: nie raten, nachfragen) oder {} (keiner). `others`: Namen der Agenten und
    Menschen im Raum (Delta wird immer ausgenommen). `partial`: der Satz ist noch nicht fertig
    (Live-Zwischentranskript): nur Anrede am Satzanfang mit Satzzeichen bzw. Gruß plus
    weiterem Wort zählt ("Steuern" allein könnte noch "Steuern sind fällig" werden)."""
    text = (text or "").strip()
    if not text:
        return {}
    sentences = [s for s in _SENT.split(text) if s.strip()]
    hits: list[str] = []
    for name in helper_names(helpers, others):
        rx = _helper_pattern(name, partial)
        if any(rx.search(s) for s in sentences):
            hits.append(name)
    # "Hey Lager-Box ..." trifft auch "Lager": der längere Name gewinnt
    hits = [h for h in hits if not any(o != h and norm(o).startswith(norm(h)) for o in hits)]
    if len(hits) == 1:
        return {"to": hits}
    if len(hits) > 1:
        return {"ambiguous": hits[:4]}
    return {}


def target_hash(name: str) -> str:
    """Kurzer Hash eines Ziels für Logs (nie der Name selbst)."""
    import hashlib  # noqa: PLC0415

    return hashlib.sha256(norm(name).encode()).hexdigest()[:8]


# Rückfrage, wenn zwei Helfer passen (fester Satz, kein Modell)
HELPER_ASK_DE = "Meinst du {a} oder {b}?"
HELPER_ASK_EN = "Do you mean {a} or {b}?"


def helper_ask_line(names: list[str], *, en: bool = False) -> str:
    names = [n for n in names if n]
    a = ", ".join(names[:-1]) if len(names) > 2 else (names[0] if names else "")
    b = names[-1] if len(names) > 1 else ""
    return (HELPER_ASK_EN if en else HELPER_ASK_DE).format(a=a, b=b)


# Kurze Bestätigung (Produktentscheidung 21.10.): an einen Helfer adressierte Sätze bestätigt Delta immer kurz
# und wörtlich (session.say bzw. Live-Ansage, nie LLM), nur mit dem Helfer-Namen, nie mit
# Satzfragmenten; wechselnd, je Helfer gedrosselt (HELPER_ACK_GAP_S). Solo (Delta spricht als
# der Agent): neutral, keine Ich-Form ("Gebe ich ... weiter" klänge, als täte es der Agent).
HELPER_ACK_GAP_S = 20.0
HELPER_ACK_DE = ("Geht an {n}.", "Gebe ich an {n} weiter.", "{n} bekommt das.", "Ist bei {n}.")
HELPER_ACK_EN = ("Going to {n}.", "Passing that to {n}.", "{n} gets that.", "That's with {n}.")
HELPER_ACK_SOLO_DE = ("Geht an {n}.", "{n} bekommt das.", "Ist bei {n}.")
HELPER_ACK_SOLO_EN = ("Going to {n}.", "{n} gets that.", "That's with {n}.")


def helper_ack_line(name: str, n: int = 0, *, en: bool = False, solo: bool = False) -> str:
    if solo:
        lines = HELPER_ACK_SOLO_EN if en else HELPER_ACK_SOLO_DE
    else:
        lines = HELPER_ACK_EN if en else HELPER_ACK_DE
    return lines[n % len(lines)].format(n=name)


class HelperAck:
    """Drossel + Wechsel der Bestätigung: je Helfer (norm) höchstens eine je gap_s, die Sätze
    wechseln reihum über alle Helfer. take() -> Satz oder None (gedrosselt)."""

    def __init__(self, gap_s: float = HELPER_ACK_GAP_S) -> None:
        self.gap_s = gap_s
        self._at: dict[str, float] = {}
        self._n = 0

    def take(self, name: str, now: float, *, en: bool = False, solo: bool = False) -> str | None:
        k = norm(name)
        last = self._at.get(k)
        if not k or (last is not None and now - last < self.gap_s):
            return None
        self._at[k] = now
        while len(self._at) > 50:
            self._at.pop(next(iter(self._at)))
        line = helper_ack_line(name, self._n, en=en, solo=solo)
        self._n += 1
        return line
