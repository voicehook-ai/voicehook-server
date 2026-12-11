"""Karte GVFBY8HM (Team 09.11., ember-nova-ivory-UNAL): derselbe Inhaber-Satz weckte Bodo rund jede
Minute neu (seq 19, 20, 22, 23). Ursache: Im Halte-Modus schickt der Worker dieselbe Zeile (gleiche id)
mit wachsendem Text erneut als final; die Anrede wurde jedes Mal am GANZEN Text bestimmt, der früh
genannte Name weckte bei jedem weiteren Stück wieder. Jetzt bestimmt nur der neue Teil die Anrede."""
from agent import addressing as ad

AGENTS = {"bodo-devbox-1712": "[R] 🛡️ Bodo · Head of Infrastructure", "timo-qwpn": "Timo"}  # echtes Label aus dem Call


def _wake(ctx: ad.AddressContext, seg: str, text: str) -> dict:
    part = ctx.fresh_part(seg, text)
    return ad.wake_fields(ad.resolve(part, AGENTS, ["Inhaber"]))["wake"]


def test_fresh_part_nur_neuer_text():
    c = ad.AddressContext()
    assert c.fresh_part("u-1", "Bodo, prüf bitte die Zapmail-Postfächer.") == \
        "Bodo, prüf bitte die Zapmail-Postfächer."
    assert c.fresh_part("u-1", "Bodo, prüf bitte die Zapmail-Postfächer. Und die Rechnungen.") == \
        "Und die Rechnungen."
    # dieselbe Fassung erneut (zweiter Empfänger): ganzer Text, gleiche Anrede
    t = "Bodo, prüf bitte die Zapmail-Postfächer. Und die Rechnungen."
    assert c.fresh_part("u-1", t) == t
    assert c.fresh_part("u-2", "Neue Zeile.") == "Neue Zeile."
    assert c.fresh_part(None, "ohne id") == "ohne id"
    assert c.fresh_part("u-3", "Hallo") == "Hallo"
    assert c.fresh_part("u-3", "Ganz anders") == "Ganz anders"   # kein Präfix: ganzer Text


def test_repro_gehaltene_zeile_weckt_bodo_nur_einmal(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_DELTA_HUB", "1")
    c = ad.AddressContext()
    first = "Ja, prüf bitte auch die neuen Zapmail-Postfächer, Bodo."
    w1 = _wake(c, "u-9", first)
    assert w1["scope"] == "agents" and w1["ids"] == ["bodo-devbox-1712"]
    text = first
    for more in (" Und schau, ob die Postfächer pausiert sind.", " Natali hat schon Mails verschickt.",
                 " Die E-Mails werden dann auch gezählt."):
        text += more
        w = _wake(c, "u-9", text)
        assert w["scope"] == "none" and w["ids"] == [], (more, w)
    # nennt Inhaber später in derselben Zeile Timo, weckt das nur Timo
    text += " Timo, kannst du das notieren?"
    w = _wake(c, "u-9", text)
    assert w["ids"] == ["timo-qwpn"]


def test_neue_zeile_mit_name_weckt_wieder(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_DELTA_HUB", "1")
    c = ad.AddressContext()
    assert _wake(c, "u-1", "Bodo, bitte prüfen.")["ids"] == ["bodo-devbox-1712"]
    assert _wake(c, "u-2", "Bodo, noch eine Sache.")["ids"] == ["bodo-devbox-1712"]


# ----- Labels mit Kürzel-Präfix ("[R] 🛡️ Bodo · Head of ...") -------------------------------------

def test_praefix_label_ist_mit_vornamen_ansprechbar(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_DELTA_HUB", "1")
    agents = {"b": "[R] 🛡️ Bodo · Head of Infrastructure", "n": "[R] 🧭 Nele · Chief of Staff", "t": "Timo"}
    assert ad.resolve("Bodo, bitte prüfen.", agents, ["Inhaber"])["ids"] == ["b"]
    assert ad.resolve("Kannst du das machen, Nele?", agents, ["Inhaber"])["ids"] == ["n"]
    assert ad.resolve("Das ist gut so.", agents, ["Inhaber"])["ids"] == []


def test_names_target_erkennt_vornamen_im_praefix_label():
    from agent.deltaroute import names_target

    assert names_target("Bodo, prüf bitte die Postfächer", "[R] 🛡️ Bodo · Head of Infrastructure")
    assert names_target("sag das Nele", "[R] 🧭 Nele · Chief of Staff")
    assert not names_target("prüf bitte die Postfächer", "[R] 🛡️ Bodo · Head of Infrastructure")
    assert names_target("Timo bitte", "Timo") and not names_target("bitte", "Timo")


def test_helfer_watcher_und_gattungswort_kein_vorname():
    from agent.deltaroute import names_target

    assert ad.first_name("[R] 🛡️ Bodo · Head of Infrastructure") == "Bodo"
    for lb in ("devbox: general-purpose 2da3", "Clea: [R] ⚓ Ilka · Head of Product (Session Watcher)",
               "Session Watcher", "Timo", "devbox general-purpose", "Agent Smith"):
        assert ad.first_name(lb) is None, lb
    assert not names_target("devbox soll das machen", "devbox: general-purpose 2da3")
    assert not names_target("Clea, schau mal", "Clea: [R] ⚓ Ilka · Head of Product (Session Watcher)")
    assert names_target("bitte an devbox: general-purpose 2da3", "devbox: general-purpose 2da3")
    assert ad.first_word_aliases(["devbox: general-purpose 2da3", "Session Watcher"]) == {}
    assert ad.first_name("Claude Code") == "Claude"   # Produktname bleibt ansprechbar


def test_worker_stempelt_seg_fresh_continued():
    """Team 09.11. (CLI fix/user-fortsetzung): das Nutzer-Final an die Agenten trägt seg (Zeilen-id),
    fresh (nur der neue Teil) und continued; text bleibt voll für ältere CLIs."""
    import inspect

    from agent import worker

    src = inspect.getsource(worker)
    assert src.count("**_seg_fields(obj, res)") == 2            # Agenten-Turn und Helfer-Turn
    assert 'res["fresh"], res["continued"] = part, part != text' in src
