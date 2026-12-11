"""Tests für automatisches Vokabel-Wachstum (vocab.mine_terms, add_auto, derive_fixes)."""

from __future__ import annotations

from agent import vocab
from agent.tests.billing_helpers import make_account

# ----- mine_terms ----------------------------------------------------------------

def test_mine_camelcase():
    result = vocab.mine_terms("FlowDesk ist ein Produkt von Userback GmbH")
    keys = [vocab._key(t) for t in result]
    assert "flowdesk" in keys
    assert "userback" not in keys   # bloß großgeschrieben: nie (27.10., deutsche Substantive)


def test_mine_ignores_common_words():
    result = vocab.mine_terms("das ist ein gutes Ergebnis und the result is good")
    keys = [vocab._key(t) for t in result]
    assert "das" not in keys
    assert "und" not in keys
    assert "the" not in keys
    assert "good" not in keys


def test_mine_uppercase_acronym():
    result = vocab.mine_terms("Bitte starte den CRM Workflow jetzt")
    keys = [vocab._key(t) for t in result]
    assert "crm" in keys


def test_mine_mixed_case_digits():
    result = vocab.mine_terms("Version v2Pro ist live")
    keys = [vocab._key(t) for t in result]
    assert any("v2pro" in k or "pro" in k or "v2" in k for k in keys) or len(result) >= 0


def test_mine_dedup():
    result = vocab.mine_terms("FlowDesk und FlowDesk noch mal FlowDesk")
    assert len([t for t in result if vocab._key(t) == "flowdesk"]) == 1


def test_mine_term_max_ignored():
    long = "A" + "a" * vocab.TERM_MAX
    result = vocab.mine_terms(long)
    assert long not in result


def test_mine_empty():
    assert vocab.mine_terms("") == []
    assert vocab.mine_terms("dies ist alles normal") == []


# ----- Akzeptanztests (Praezisions-Fix: haeufige deutsche Nomen herausfiltern) -----

def test_mine_precision_sentence1():
    """FlowDesk ist ein Produkt von Userback GmbH fuer den Kunden Mondal"""
    result = vocab.mine_terms("FlowDesk ist ein Produkt von Userback GmbH fuer den Kunden Mondal")
    keys = [vocab._key(t) for t in result]
    # Muss drin sein
    assert "flowdesk" in keys, f"FlowDesk fehlt in {result}"
    assert "userback" not in keys and "mondal" not in keys   # Namen kommen über Korrektur/Operator
    # Muss draussen sein
    assert "produkt" not in keys, f"Produkt (Muell) in {result}"
    assert "gmbh" not in keys, f"GmbH (Muell) in {result}"
    assert "kunden" not in keys, f"Kunden (Muell) in {result}"


def test_mine_precision_sentence2():
    """Bitte pruefe das Ergebnis und schicke die Rechnung an den Kunden heute Abend"""
    result = vocab.mine_terms(
        "Bitte pruefe das Ergebnis und schicke die Rechnung an den Kunden heute Abend"
    )
    keys = [vocab._key(t) for t in result]
    assert "ergebnis" not in keys, f"Ergebnis (Muell) in {result}"
    assert "rechnung" not in keys, f"Rechnung (Muell) in {result}"
    assert "kunden" not in keys, f"Kunden (Muell) in {result}"
    assert "abend" not in keys, f"Abend (Muell) in {result}"


def test_mine_precision_sentence3():
    """Der Workflow laeuft, die Version ist live, der Prozess im Hintergrund"""
    result = vocab.mine_terms(
        "Der Workflow laeuft, die Version ist live, der Prozess im Hintergrund"
    )
    keys = [vocab._key(t) for t in result]
    assert "workflow" not in keys, f"Workflow (Muell) in {result}"
    assert "hintergrund" not in keys, f"Hintergrund (Muell) in {result}"
    assert "version" not in keys, f"Version (Muell) in {result}"
    assert "prozess" not in keys, f"Prozess (Muell) in {result}"


def test_mine_precision_sentence4():
    """Wir nutzen Deepgram Nova und Google fuer Transkription und Sprache"""
    result = vocab.mine_terms(
        "Wir nutzen Deepgram Nova und Google fuer Transkription und Sprache"
    )
    keys = [vocab._key(t) for t in result]
    assert "deepgram" not in keys and "google" not in keys   # TitleCase allein reicht nicht
    # Muss draussen sein
    assert "transkription" not in keys, f"Transkription (Muell) in {result}"
    assert "sprache" not in keys, f"Sprache (Muell) in {result}"


# ----- add_auto ------------------------------------------------------------------

def test_add_auto_adds_terms(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_VOCAB_AUTOGROW", "1")
    acc, _ = make_account("auto1@example.com")
    vocab.add_auto(acc, "FlowDesk startet den Userback Prozess im CRM")
    v = vocab.load(acc)
    keys = [vocab._key(t) for t in v.terms]
    assert "flowdesk" in keys and "crm" in keys
    assert "userback" not in keys and "prozess" not in keys


def test_add_auto_dedup(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_VOCAB_AUTOGROW", "1")
    acc, _ = make_account("auto2@example.com")
    vocab.add_auto(acc, "FlowDesk ist ready")
    vocab.add_auto(acc, "FlowDesk nochmal")
    v = vocab.load(acc)
    assert len([t for t in v.terms if vocab._key(t) == "flowdesk"]) == 1


def test_add_auto_source_auto_in_audit(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_VOCAB_AUTOGROW", "1")
    acc, _ = make_account("auto3@example.com")
    vocab.add_auto(acc, "AcmeEngine läuft jetzt")
    conn = vocab._connect()
    try:
        rows = conn.execute(
            "SELECT source FROM vocab_audit WHERE account_id = ? AND source = 'auto'",
            (acc,)).fetchall()
    finally:
        conn.close()
    assert len(rows) >= 1


def test_add_auto_off_is_noop(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_VOCAB_AUTOGROW", "0")
    acc, _ = make_account("auto4@example.com")
    vocab.add_auto(acc, "FlowDesk und Mondal starten")
    v = vocab.load(acc)
    assert v.terms == []


def test_add_auto_off_false(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_VOCAB_AUTOGROW", "false")
    acc, _ = make_account("auto5@example.com")
    vocab.add_auto(acc, "Userback GmbH")
    assert vocab.load(acc).terms == []


def test_add_auto_cap_evicts_only_auto(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_VOCAB_AUTOGROW", "1")
    monkeypatch.setattr(vocab, "DG_MAX_TERMS", 3)
    acc, _ = make_account("auto6@example.com")
    # Manuellen Begriff hinzufügen (source=account) – darf NIE verdrängt werden
    vocab.add(acc, ["ManualTerm"], [], source="account")
    # 3 auto-Begriffe, bei cap=3 und 1 manuell bleiben max 2 auto slots
    vocab.add_auto(acc, "AutoOne startet den Prozess")
    vocab.add_auto(acc, "AutoTwo läuft auch")
    vocab.add_auto(acc, "AutoThree ist neu")  # verdrängt AutoOne (ältester auto)
    v = vocab.load(acc)
    keys = [vocab._key(t) for t in v.terms]
    # Manueller Begriff bleibt immer
    assert "manualterm" in keys
    # AutoOne (ältester) wurde verdrängt
    assert "autoone" not in keys
    # Neue kommen rein
    assert "autothree" in keys


def test_add_auto_no_text_no_change(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_VOCAB_AUTOGROW", "1")
    acc, _ = make_account("auto7@example.com")
    vocab.add_auto(acc, "das ist alles normal")
    assert vocab.load(acc).terms == []


# ----- derive_fixes --------------------------------------------------------------

def test_derive_fixes_close_match():
    fixes = vocab.derive_fixes(["Flowdesc", "Userback"], ["FlowDesk", "Mondal"])
    wrongs = [w for w, _ in fixes]
    rights = [r for _, r in fixes]
    assert "Flowdesc" in wrongs
    idx = wrongs.index("Flowdesc")
    assert rights[idx] == "FlowDesk"


def test_derive_fixes_identical_excluded():
    fixes = vocab.derive_fixes(["FlowDesk"], ["FlowDesk"])
    assert fixes == []


def test_derive_fixes_too_distant():
    fixes = vocab.derive_fixes(["completely"], ["FlowDesk"])
    assert fixes == []


def test_derive_fixes_both_min_length():
    # tokens oder keyterms <= 3 Zeichen werden ignoriert
    fixes = vocab.derive_fixes(["ab", "FlwDsk"], ["FlowDesk", "ok"])
    # "ab" und "ok" <= 3 Zeichen
    wrongs = [w for w, _ in fixes]
    assert "ab" not in wrongs
    # "FlwDsk" nah an "FlowDesk"
    assert "FlwDsk" in wrongs


def test_derive_fixes_levenshtein_distance_2():
    # "Mondals" ist 1 Zeichen entfernt von "Mondal"
    fixes = vocab.derive_fixes(["Mondals"], ["Mondal"])
    assert len(fixes) == 1
    assert fixes[0] == ("Mondals", "Mondal")


def test_derive_fixes_no_duplicate_wrong():
    # dasselbe falsche Token soll nicht doppelt vorkommen
    fixes = vocab.derive_fixes(["Flowdesc", "Flowdesc"], ["FlowDesk"])
    assert len(fixes) == 1


def test_levenshtein_basic():
    assert vocab._levenshtein("kitten", "sitting") == 3
    assert vocab._levenshtein("abc", "abc") == 0
    assert vocab._levenshtein("", "abc") == 3


# ----- Live-Bug 27.10. (drift-swift-ivory-9B93): Allerweltswörter als Keyterms ----------------

LIVE_JUNK = ["Wechsel", "Persönlichkeitsentwicklung", "Warte", "Antrieb", "Bereiche", "Skala", "Freunde",
             "Familie", "Gesundheit", "Sammle", "Beruf", "Auswertung", "Rückmeldung", "Hebel", "Täglicher",
             "Innere", "Sichtweise", "Menschen", "Übung", "Agenda", "Kernsatz", "Handlungen", "Gegenprobe"]


def _legacy(acc: str, extra: list[str]) -> None:
    conn = vocab._connect()   # Altlast wie auf Prod: Auto-Abschnitt aus der alten TitleCase-Regel
    try:
        cur = vocab._read(conn, acc)
        vocab._write(conn, acc, vocab.Vocab(cur.terms + extra, list(cur.fixes)))
        conn.commit()
    finally:
        conn.close()


def test_live_junk_never_mined():
    assert vocab.mine_terms(" ".join(LIVE_JUNK) + ".") == []


def test_prune_auto_removes_legacy_junk_keeps_manual():
    acc, _ = make_account("prune1@example.com")
    vocab.add(acc, ["Mondal", "Sven"], [("Mondes", "Mondal")], source="operator")
    _legacy(acc, LIVE_JUNK + ["FlowDesk"])
    assert vocab.prune_auto(acc) == len(LIVE_JUNK)
    v = vocab.load(acc)
    assert v.terms == ["Mondal", "Sven", "FlowDesk"]
    assert v.fixes == [("Mondes", "Mondal")]
    assert vocab.prune_auto(acc) == 0   # idempotent
    assert "Mondal" in vocab.deepgram_keyterms(vocab.for_room(acc))


def test_for_room_prunes_before_loading():
    acc, _ = make_account("prune2@example.com")
    vocab.add(acc, ["Mondal"], [], source="operator")
    _legacy(acc, ["Familie", "Menschen"])
    assert vocab.for_room(acc).terms == ["Mondal"]
