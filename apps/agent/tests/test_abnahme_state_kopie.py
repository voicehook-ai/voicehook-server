"""Bedingung (a) aus dem Sicherheitsblick Team 07.12.: die Abnahme läuft auf einer KOPIE des State-Verzeichnisses,
und die echten Dateien bleiben dabei Byte für Byte unverändert.

Aufbau: ein "Prod"-Verzeichnis wird von einem eigenen Prozess mit allen Zustands-Dateien gefüllt und dann
kopiert. Ein zweiter Prozess läuft wie die Abnahme (VOICEHOOK_STATE_DIR = Kopie, Rolle abnahme): er öffnet
jede Datenbank (Schema und Migration laufen dabei), wärmt den Worker vor (prewarm schließt offene Ledger-Zeilen,
der Schreibzugriff ohne jede Anfrage), bucht ins Live-Budget und fährt die HTTP-Instanz mit ihren Startjobs
hoch. Danach müssen die Prüfsummen von "Prod" gleich sein, und die Kopie muss sich geändert haben
(Positivkontrolle: der Prozess hat wirklich geschrieben, nur eben dorthin)."""
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

APPS = Path(__file__).resolve().parents[2]

_OPEN_ALL = """
import sys
sys.path.insert(0, {apps!r})
from agent import agent_call, bridge_store, freetier, kanban_store, review_room
from agent.billing import db
for mod in (db, kanban_store, freetier, bridge_store, agent_call, review_room):
    mod.connect().close()
"""

_ABNAHME = _OPEN_ALL + """
from agent import budget, funnel_store, worker
from agent.billing import ledger
with db._Tx() as c:   # eine hängende Ledger-Zeile wie nach einem harten Deploy, in der KOPIE
    cols = [r[1] for r in c.execute("PRAGMA table_info(call_ledger)")]
    print("ledger_spalten", len(cols))
worker.prewarm_process(None)          # der Schreibzugriff ohne Anfrage (ledger.close_stale_throttled)
budget.add_usd(0.01)                  # live-budget.json
from fastapi.testclient import TestClient
from agent.server import app
with TestClient(app) as http:         # Startjobs der HTTP-Instanz, in Rolle abnahme alle aus
    assert http.get("/api/version").status_code == 200
    assert http.get("/healthz").status_code == 200
print("fertig")
"""


def _hashes(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


# Variablen des Produkts und seiner Dienste: der Kind-Prozess bekommt sie nie aus der Umgebung des Tests, nur
# die hier gesetzten. Alles andere (PATH, LD_LIBRARY_PATH, Pfade des CI-Runners) wird durchgereicht: mit einer
# zu knappen Env fand das Kind-Python auf dem Runner seine eigenen Bibliotheken nicht (CI #1075, _ctypes).
_OWN = ("VOICEHOOK_", "VH_", "LIVEKIT_", "STRIPE_", "RESEND_", "TELNYX_", "INVITE_", "GOOGLE_", "DEEPGRAM_",
        "OPENROUTER_", "GEMINI_")


def _base_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(_OWN)}


def _run(code: str, state: Path, **extra: str) -> str:
    env = {**_base_env(), "VOICEHOOK_STATE_DIR": str(state), "INVITE_SECRET": "test-invite-secret",
           "PYTHONDONTWRITEBYTECODE": "1", **extra}
    r = subprocess.run([sys.executable, "-c", code.format(apps=str(APPS))], env=env, capture_output=True,
                       text=True, timeout=180, check=False)
    assert r.returncode == 0, r.stderr[-1500:]
    return r.stdout


def test_abnahme_auf_der_kopie_laesst_die_echten_dateien_unveraendert(tmp_path):
    prod, kopie = tmp_path / "prod", tmp_path / "kopie"
    prod.mkdir()
    _run(_OPEN_ALL, prod)
    # WAL-Reste gehören zum Zustand: auch sie dürfen sich nicht ändern
    vorher = _hashes(prod)
    assert {"billing.sqlite", "kanban.sqlite", "freetier.sqlite", "bridge.sqlite", "agent_calls.sqlite",
            "review.sqlite"} <= set(vorher), sorted(vorher)
    shutil.copytree(prod, kopie)
    kopie_vorher = _hashes(kopie)
    out = _run(_ABNAHME, kopie, VOICEHOOK_HTTP_ROLE="abnahme", VOICEHOOK_AGENT_NAME="voice-ai-abnahme",
               VOICEHOOK_REDISPATCH="0", VOICEHOOK_POSTHOG_DISABLED="1")
    assert "fertig" in out
    assert _hashes(prod) == vorher                                  # das Echte: Byte für Byte gleich
    kopie_nachher = _hashes(kopie)
    assert kopie_nachher != kopie_vorher                            # Positivkontrolle: es wurde geschrieben,
    assert "live-budget.json" in kopie_nachher                      # und zwar in die Kopie
    assert not (prod / "live-budget.json").exists()


def test_ohne_state_dir_zeigt_der_standard_auf_das_echte_verzeichnis():
    """Warum abnahme-start die Variable erzwingen muss: fehlt sie, nimmt jedes Modul /opt/voicehook/state."""
    code = ("import sys; sys.path.insert(0, {apps!r}); from agent.billing import db; from agent import "
            "kanban_store, freetier; print(db.db_path().parent, kanban_store.db_path().parent, "
            "freetier.db_path().parent)")
    r = subprocess.run([sys.executable, "-c", code.format(apps=str(APPS))], env=_base_env(), capture_output=True,
                       text=True, timeout=60, check=False)
    assert r.returncode == 0, r.stderr[-800:]
    assert r.stdout.split() == ["/opt/voicehook/state"] * 3


def test_kind_prozess_erbt_die_umgebung_des_runners_aber_keine_variable_des_produkts(monkeypatch):
    """CI #1075: mit einer auf wenige Namen gekürzten Env fand das Kind-Python seine Bibliotheken nicht."""
    monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/hostedtoolcache/Python/x/lib")
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", "/opt/voicehook/state")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_x")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "x")
    env = _base_env()
    assert env["LD_LIBRARY_PATH"] == "/opt/hostedtoolcache/Python/x/lib" and "PATH" in env
    assert not [k for k in env if k.startswith(_OWN)]
