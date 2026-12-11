"""Unterbrechungsmarker für Deltas eigene Aufzählungen (Produktentscheidung 10.12.2026).

„… wenn er ne liste aufzählt mit 3 sachen und ich sag ‚JA DAS!‘ beim 2. punkt, soll er wissen, welches
ich meinte.“

Messung vor dem Bau (Team 10.12., Szenario 3 Punkte):
- Ein kurzer Einwurf (~0,6 s, z. B. „Ja, das!“) bricht Delta gar nicht ab: Barge-in braucht
  `relay.barge_min_s` (Default 1,0 s) zusammenhängende Sprache plus ein echtes Wort. Delta spricht alle
  Punkte zu Ende, das LLM sieht die ganze Liste und keine Stelle, an der der Nutzer reinkam.
- Ein längerer Einwurf bricht ab, aber erst ~1,1 s nach seinem Sprechbeginn. Im Kontext steht der bis
  zur Abbruchstelle gesprochene Text, Punkt 3 ist dann schon angefangen. Das `interrupted`-Flag des
  livekit-ChatMessage geht nicht ans LLM.
- Den Block „gehört⟂ / nicht mehr gehört“ (relay.barge_context, 22.10.) gibt es nur für
  Agent-Ansagen (operator.say), nicht für Deltas eigene Antworten.

Regel: Begann der Nutzer zu sprechen (VAD-Start), während Delta eine Aufzählung sprach, bekommt der
NÄCHSTE Delta-Turn genau einmal eine Systemnotiz: zuletzt vollständig gesagter Punkt zum Zeitpunkt des
VAD-Starts, angefangener Punkt, ungesagter Rest. Die Grenze gilt beim VAD-Start, nicht beim Abbruch.

Position im Text: Chirp3-HD liefert keine Wort-Zeitmarken (worker.install_no_speaking_rate). Ist die
Ausgabe zu Ende (Sprechbeginn und -ende bekannt), rechnet der Marker über den Anteil der echten
Ausgabedauer (Quelle „Audio-Dauer“) auf die Silben des tatsächlich gesprochenen Texts. Läuft sie noch,
über livekits Standardrate 3,83 Silben/s (Quelle „Schätzung“). Beide Quellen stehen im Marker.

Keine Wortliste für die Erkennung von Bezügen („das“, „ja“): die Notiz nennt den Punkt, das LLM
entscheidet. Nur im RAM des Calls, nichts auf Platte, Log nur Zahlen.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

OWN_MARK_ID = "vh_own_mark"
OWN_MARK_MAX_AGE_S = 30.0          # Marker älter als das: verfallen (kein Bezug mehr zum nächsten Turn)
STANDARD_SPEECH_RATE = 3.83        # livekit transcription/synchronizer.py, Silben je Sekunde
TOLERANZ_SILBEN = 2                # ~0,5 s: so viel darf vom Punkt fehlen, damit er als gesagt zählt

_ORD_DE = ("erstens", "zweitens", "drittens", "viertens", "fünftens", "sechstens", "siebtens", "achtens")
_ORD_EN = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth")
_ORD_EN2 = ("firstly", "secondly", "thirdly", "fourthly", "fifthly")

# Aufzählungsmarken am Satz- oder Zeilenanfang (oder nach Doppelpunkt/Semikolon):
#   1. / 1) / (1)   Erstens/Zweitens/…   First/Second/… (mit Komma)   - / • / *   A) / A: / Option A
_LEAD = r"(?:(?<=^)|(?<=[\n.:;!?])\s*|(?<=,)\s+)"
_PATTERNS = (
    ("num", re.compile(_LEAD + r"\(?([1-9])[.)]\s+", re.M)),
    ("ord_de", re.compile(_LEAD + r"(" + "|".join(_ORD_DE) + r")\b", re.I | re.M)),
    ("ord_en", re.compile(_LEAD + r"(" + "|".join(_ORD_EN2 + _ORD_EN) + r")\b(?=,)", re.I | re.M)),
    ("dash", re.compile(r"(?:^|\n)\s*([-•*–])\s+", re.M)),
    ("abc", re.compile(_LEAD + r"(?:Option\s+|Variante\s+|Möglichkeit\s+)?([A-D])(?:[):]\s+|\s*[,–-]\s+)", re.M)),
)


@dataclass(frozen=True)
class Punkt:
    nr: int
    start: int
    end: int
    text: str


def punkte(text: str | None) -> list[Punkt]:
    """Aufzählungspunkte in `text` (mindestens 2 derselben Art, in Reihenfolge), sonst []."""
    if not text:
        return []
    best: list[tuple[int, str]] = []
    for kind, rx in _PATTERNS:
        hits = [(m.start(1) if kind != "dash" else m.start(1), m.group(1)) for m in rx.finditer(text)]
        hits = _folge(kind, hits)
        if len(hits) >= 2 and (not best or hits[0][0] < best[0][0] or len(hits) > len(best)):
            best = hits
    if len(best) < 2:
        return []
    out: list[Punkt] = []
    for n, (pos, _lab) in enumerate(best):
        end = best[n + 1][0] if n + 1 < len(best) else _satzende(text, pos)
        seg = text[pos:end].strip()
        out.append(Punkt(n + 1, pos, pos + len(text[pos:end].rstrip()), seg))
    return out


def _folge(kind: str, hits: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Nur eine fortlaufende Folge zählt (1,2,3 / erstens, zweitens / A, B); Striche immer."""
    if kind == "dash" or not hits:
        return hits
    def rank(lab: str) -> int:
        lo = lab.lower()
        if lo.isdigit():
            return int(lo)
        if lo in _ORD_DE:
            return _ORD_DE.index(lo) + 1
        if lo in _ORD_EN2:
            return _ORD_EN2.index(lo) + 1
        if lo in _ORD_EN:
            return _ORD_EN.index(lo) + 1
        return ord(lab.upper()) - ord("A") + 1
    out: list[tuple[int, str]] = []
    for pos, lab in hits:
        if rank(lab) == len(out) + 1:
            out.append((pos, lab))
        elif rank(lab) == 1:
            out = [(pos, lab)]
    return out


def _satzende(text: str, start: int) -> int:
    """Ende des Satzes, in dem der letzte Punkt steht (die Marke selbst, z. B. „3.“, zählt nicht)."""
    ws = re.compile(r"\s").search(text, start)
    m = re.compile(r"[.!?](?=\s|$)|\n").search(text, ws.end() if ws else start)
    return m.end() if m else len(text)


def silben(text: str) -> int:
    """Silben wie livekits Synchronizer (hyphenate_word je Wort, mindestens 1)."""
    from livekit.agents.tokenize.basic import hyphenate_word

    n = 0
    for w in re.findall(r"[\wÄÖÜäöüß]+", text or ""):
        n += max(1, len(hyphenate_word(w)))
    return n


def pos_nach_silben(text: str, n: float, *, laufend: bool = False) -> int:
    """Zeichenposition in `text` nach `n` Silben (Wortgrenze). `laufend`: ein angefangenes Wort zählt
    als gehört (Ende des Worts), sonst abgerundet auf seinen Anfang."""
    from livekit.agents.tokenize.basic import hyphenate_word

    if n <= 0:
        return 0
    acc = 0
    for m in re.finditer(r"[\wÄÖÜäöüß]+", text or ""):
        vor = acc
        acc += max(1, len(hyphenate_word(m.group(0))))
        if acc > n:
            return m.end() if laufend and n > vor else m.start()
    return len(text or "")


def heard_pos(text: str, *, vad_s: float, dauer_s: float | None) -> tuple[int, str]:
    """Zeichenposition in `text` beim VAD-Start (`vad_s` Sekunden nach Sprechbeginn).
    `dauer_s` = gemessene Ausgabedauer genau dieses `text` (Ende bekannt) -> Anteil der Silben
    (Quelle audio); sonst livekits Standardrate (Quelle schaetzung)."""
    total = silben(text)
    if dauer_s and dauer_s > 0:
        n = total * min(1.0, max(0.0, vad_s / dauer_s))
        return pos_nach_silben(text, n, laufend=True), "audio"
    return pos_nach_silben(text, max(0.0, vad_s) * STANDARD_SPEECH_RATE, laufend=True), "schaetzung"


def lage(pts: list[Punkt], pos: int, text: str = "") -> tuple[Punkt | None, Punkt | None]:
    """(zuletzt vollständig gesagter Punkt, angefangener Punkt) bei Zeichenposition `pos`. Ein Punkt
    gilt als vollständig, wenn von ihm höchstens TOLERANZ_SILBEN fehlen: die Position ist eine
    Schätzung auf Wortgrenzen (abgerundet), ~0,5 s Unschärfe."""
    fertig = None
    halb = None
    for p in pts:
        if p.end <= pos + 1 or (p.start < pos and text and silben(text[pos:p.end]) <= TOLERANZ_SILBEN):
            fertig = p
        elif p.start < pos:
            halb = p
            break
        else:
            break
    return fertig, halb


FAST_FERTIG = 0.65          # ab diesem Anteil gesagten Inhalts (ohne Marke) gilt ein angefangener Punkt als „gemeint“
KAUM_BEGONNEN = 0.25        # bis zu diesem Anteil ist der nächste Punkt kaum angefangen: gemeint ist der vorige
SCHAETZ_FEHLER = 0.2        # Startwert 3,83 Silben/s: echte Raten 3,2–4,5 weichen bis ~17 % ab
RATE_PROBEN = 7             # gleitender Median über so viele zu Ende gesprochene eigene Antworten
RATE_MIN_SILBEN = 6         # kürzere Antworten sind als Probe zu ungenau
RATE_GRENZEN = (2.0, 7.0)   # Silben/s außerhalb: Messfehler (Hänger, Stille), keine Probe
RATE_AUSREISSER = 0.35      # ab 3 Proben: Abweichung vom Median darüber -> verworfen


class Sprechrate:
    """Sprechrate dieses Calls aus Deltas zu Ende gesprochenen eigenen Antworten (Silben ÷ gemessene
    Ausgabedauer), gleitender Median der letzten RATE_PROBEN, Ausreißer verworfen. Nur RAM.
    Ohne Probe gilt livekits Standardrate 3,83 mit ±20 % Unsicherheit; mit k Proben schrumpft das
    Fenster auf max(5 %, 10 %/√k)."""

    def __init__(self) -> None:
        self.proben: list[float] = []
        self.verworfen = 0

    def probe(self, text: str, dauer_s: float) -> bool:
        n = silben(text)
        if n < RATE_MIN_SILBEN or not dauer_s or dauer_s <= 0:
            return False
        r = n / dauer_s
        lo, hi = RATE_GRENZEN
        if not lo <= r <= hi or (len(self.proben) >= 3 and abs(r / self.rate() - 1) > RATE_AUSREISSER):
            self.verworfen += 1
            return False
        self.proben = [*self.proben, r][-RATE_PROBEN:]
        return True

    def rate(self) -> float:
        if not self.proben:
            return STANDARD_SPEECH_RATE
        xs = sorted(self.proben)
        m = len(xs) // 2
        return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2

    def fehler(self) -> float:
        k = len(self.proben)
        return SCHAETZ_FEHLER if k == 0 else max(0.05, 0.10 / k ** 0.5)


def _grenzen(p: Punkt, text: str) -> tuple[float, float, float]:
    """Silben bis Anfang, bis Inhalt (nach der Marke „Zweitens“, „2.“, „-“, „A)“) und bis Ende des Punkts."""
    m = re.match(r"\S+\s*", p.text)
    return (silben(text[:p.start]), silben(text[:p.start + (m.end() if m else 0)]), silben(text[:p.end]))


def _gemeint(pts: list[Punkt], text: str, n: float) -> tuple[int, ...]:
    """Welcher Punkt nach `n` gesprochenen Silben gemeint sein dürfte: (N,) eindeutig, (N-1, N) unklar.
    Fertig oder höchstens TOLERANZ_SILBEN vor dem Ende -> dieser; im nächsten Punkt erst die Marke oder
    unter KAUM_BEGONNEN des Inhalts -> der vorige; ab FAST_FERTIG -> der angefangene; dazwischen unklar."""
    fertig = halb = None
    anteil = 0.0
    for p in pts:
        s0, sc, s1 = _grenzen(p, text)
        if n >= s1 - TOLERANZ_SILBEN / 2:
            fertig = p
        elif n > s0:
            halb, anteil = p, max(0.0, n - sc) / max(1.0, s1 - sc)
            break
        else:
            break
    if halb is None:
        return (fertig.nr,) if fertig else ()
    if anteil >= FAST_FERTIG or fertig is None:
        return (halb.nr,)
    if anteil <= KAUM_BEGONNEN:
        return (fertig.nr,)
    return (fertig.nr, halb.nr)


def deutung(text: str, n: float, *, fenster: float = 0.0) -> tuple[int, ...]:
    """Gemeinte Punkte über das Unsicherheitsfenster ±`fenster` Silben um `n`: ein Punkt = „meist X“,
    zwei = nachfragen. Leer = keine Aufzählung oder VAD vor dem ersten Punkt."""
    pts = punkte(text)
    if not pts:
        return ()
    alle: set[int] = set()
    for x in {n, max(0.0, n - fenster), n + fenster}:
        alle |= set(_gemeint(pts, text, x))
    if not alle:
        return ()
    lo, hi = min(alle), max(alle)
    if lo == hi:
        return (lo,)
    if hi - lo == 1:
        return (lo, hi)
    mitte = _gemeint(pts, text, n)   # drei Kandidaten: das Paar um die geschätzte Stelle
    if len(mitte) == 2 or not mitte:
        return mitte
    k = mitte[0]
    return (k, k + 1) if hi > k else (k - 1, k)


def marker(text: str, n: float, *, vad_s: float, quelle: str, abgebrochen: bool, en: bool = False,
           rate: float = STANDARD_SPEECH_RATE, fehler: float = SCHAETZ_FEHLER, rest_ab: int | None = None) -> str | None:
    """Systemnotiz für den nächsten Turn, oder None (keine Aufzählung / VAD vor dem ersten Punkt).
    `n` = gesprochene Silben beim VAD-Start. Nennt den letzten fertigen und den angefangenen Punkt, dazu
    „meist X“ oder bei Unklarheit (Einwurf mitten im Punkt, Schätzung über eine Punktgrenze unsicher)
    die Bitte, kurz nachzufragen."""
    pts = punkte(text)
    if not pts:
        return None
    pos = pos_nach_silben(text, n, laufend=True)
    fertig, halb = lage(pts, pos, text)
    if fertig is None and halb is None:
        return None
    fenster = 0.0 if quelle == "audio" else max(TOLERANZ_SILBEN if quelle == "schaetzung" else 1.0, fehler * n)
    gemeint = deutung(text, n, fenster=fenster)
    rest = text[pos if rest_ab is None else rest_ab:].strip()
    anteil = ""
    if halb is not None:
        s0, sc, s1 = _grenzen(halb, text)
        anteil = f" (etwa {round(100 * max(0.0, n - sc) / max(1.0, s1 - sc))} %)"
    pz = round(100 * fehler)
    r_de, r_en = f"{rate:.2f}".replace(".", ","), f"{rate:.2f}"
    q_de = ("gemessene Ausgabedauer" if quelle == "audio" else
            f"Schätzung über {r_de} Silben/s, ±{pz} %" + (" (gemessen in diesem Call)" if quelle == "kalibriert" else ""))
    q_en = ("measured playout duration" if quelle == "audio" else
            f"estimate at {r_en} syllables/s, ±{pz}%" + (" (measured in this call)" if quelle == "kalibriert" else ""))
    if en:
        lines = [f"[interruption marker] Your last reply was a list of {len(pts)} points. The user started "
                 f"speaking {vad_s:.1f} s into it (position: {q_en})"
                 + ("; you were cut off." if abgebrochen else "; you kept talking.")]
        lines.append(f"Last point fully said by then: {fertig.nr} «{fertig.text}»" if fertig
                     else "No point fully said by then.")
        if halb is not None:
            lines.append(f"Begun: point {halb.nr} «{text[halb.start:pos].strip()}»{anteil.replace('etwa', 'about')}")
        if abgebrochen and rest:
            lines.append(f"Not said: «{rest}»")
        if len(gemeint) == 1:
            lines.append(f"If the user refers to a point (\"that one\", \"yes\"), it is usually point {gemeint[0]}.")
        elif len(gemeint) == 2:
            lines.append(f"Unclear whether point {gemeint[0]} or {gemeint[1]} is meant: if the user refers to a "
                         f"point, ask briefly (\"Point {gemeint[0]} or {gemeint[1]}?\") instead of guessing.")
        return "\n".join(lines)
    lines = [f"[Unterbrechungsmarker] Deine letzte Antwort war eine Aufzählung mit {len(pts)} Punkten. "
             f"Der Nutzer begann nach {vad_s:.1f} s zu sprechen (Stelle: {q_de})"
             + ("; du wurdest abgebrochen." if abgebrochen else "; du hast weitergesprochen.")]
    lines.append(f"Bis dahin zuletzt vollständig gesagt: Punkt {fertig.nr} «{fertig.text}»" if fertig
                 else "Bis dahin war noch kein Punkt vollständig gesagt.")
    if halb is not None:
        lines.append(f"Angefangen: Punkt {halb.nr} «{text[halb.start:pos].strip()}»{anteil}")
    if abgebrochen and rest:
        lines.append(f"Nicht gesagt: «{rest}»")
    if len(gemeint) == 1:
        lines.append(f"Bezieht sich der Nutzer auf einen Punkt („das“, „ja“, „genau“), meist Punkt {gemeint[0]}.")
    elif len(gemeint) == 2:
        lines.append(f"Unklar, ob Punkt {gemeint[0]} oder {gemeint[1]} gemeint ist: bezieht sich der Nutzer auf "
                     f"einen Punkt, frag kurz nach („Punkt {gemeint[0]} oder {gemeint[1]}?“), statt zu raten.")
    return "\n".join(lines)


def with_own_mark(items: list, block: str) -> list:  # noqa: ANN001
    """Marker als System-Zeile hinter die führenden System-Zeilen (wie relay.with_barge_hint), nur
    in diesem Turn-Kontext; ein alter Marker mit derselben ID fliegt vorher raus."""
    from livekit.agents import llm as lk_llm

    items = [i for i in items if getattr(i, "id", None) != OWN_MARK_ID]
    k = 0
    while k < len(items) and getattr(items[k], "role", None) in ("system", "developer"):
        k += 1
    msg = lk_llm.ChatMessage(id=OWN_MARK_ID, role="system", content=[block])
    return items[:k] + [msg] + items[k:]


def own_marker_for(*, full: str | None, spoken: str | None, cut: bool, start: float, end: float | None,
                   vad: float, en: bool = False, sprechrate: Sprechrate | None = None,
                   info: dict | None = None) -> str | None:
    """Marker aus den Zeitpunkten der Delta-Ausgabe (Sprechbeginn `start`, Ende `end` oder None,
    VAD-Start des Nutzers `vad`) und dem vollen Text. Zu Ende gesprochen: Anteil der gemessenen
    Ausgabedauer (Quelle audio). Abgebrochen oder läuft noch: Sprechrate ab Sprechbeginn, kalibriert aus
    diesem Call (Sprechrate) oder livekits Startwert 3,83 (Schätzung)."""
    text = (full or spoken or "").strip()
    if not text or not punkte(text):
        return None
    vad_s = max(0.0, vad - start)
    sr = sprechrate or Sprechrate()
    rate, fehler = sr.rate(), sr.fehler()
    quelle_rate = "kalibriert" if sr.proben else "schaetzung"
    rest_ab = None
    if cut:
        n = vad_s * rate
        if end is not None:
            rest_ab = pos_nach_silben(text, max(0.0, end - start) * rate)
        quelle = quelle_rate
    elif end is not None and end > start:
        n, quelle = silben(text) * min(1.0, vad_s / (end - start)), "audio"
    else:
        n, quelle = vad_s * rate, quelle_rate
    block = marker(text, n, vad_s=vad_s, quelle=quelle, abgebrochen=cut, en=en, rate=rate, fehler=fehler,
                  rest_ab=rest_ab)
    if info is not None:   # fürs Log: nur Enums, kein Text
        info["quelle"] = quelle
        info["deutung"] = ("keine" if not block else "meist" if "meist Punkt" in block or "usually point" in block
                           else "frage" if "frag kurz nach" in block or "ask briefly" in block else "keine")
    return block
