"""HMAC-signed invite codes + LiveKit JWT minting.

Fixes voicehook-v3#52 (/api/token mints canPublish tokens without auth).

Invite code shape:
    <b64u(room)>.<b64u(exp_unix)>.<b64u(hmac_sig)>

The signature is HMAC-SHA256 over "<room>|<exp>" using INVITE_SECRET. The
server-side /api/token endpoint requires a valid, unexpired invite before
minting a LiveKit JWT — strangers with a leaked room slug cannot publish.

Review-room invites (review_room.py) carry a fourth part, a tag "rv:<gen>:<role>":
    <b64u(room)>.<b64u(exp)>.<b64u(tag)>.<b64u(hmac_sig)>
signed over "rv|<room>|<exp>|<tag>" (own prefix: never interchangeable with the
3-part form). <gen> is the room's current generation: rotating or revoking the room
bumps it, so every older invite is invalid at once ("revoked"). <role> "h" = room
link for the human (also valid for an agent join, the in-call copy button hands it
on), "o" = agent invite (operator join only).

Agent-call invites (agent_call.py, MCP tool create_call) use the same 4-part form with the
tag "ac:<role>", signed over "ac|<room>|<exp>|<tag>"; role "h" = link for the human (opens
and pays the call), "o" = agent invite (operator join only).

Owner-delegated invites (Produktentscheidung 28.10.) use the same 4-part form with the tag "ow", signed over
"ow|<room>|<exp>|ow". The server mints one ONLY for the logged-in room owner (server.py
_is_room_owner on the mint request); the agent that joins with it becomes the owner's own agent
(owner_agent, account Kanban). A person may open it too (like a classic invite, no extra rights).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import time
from dataclasses import dataclass


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _b64u_decode(s: str) -> bytes:
    padded = s + "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def mint_invite(room: str, ttl_seconds: int = 3600, *, secret: str | None = None, now: int | None = None) -> str:
    """Issue an invite for the given room. Default TTL = 1h."""
    secret = secret or os.environ["INVITE_SECRET"]
    if not room or "|" in room or len(room) > 200:
        raise ValueError("invalid room slug")
    exp = (now if now is not None else int(time.time())) + ttl_seconds
    msg = f"{room}|{exp}".encode()
    sig = hmac.new(secret.encode(), msg, hashlib.sha256).digest()
    return f"{_b64u(room.encode('utf-8'))}.{_b64u(str(exp).encode('ascii'))}.{_b64u(sig)}"


REVIEW_ROLES = ("h", "o")


def _review_tag(gen: int, role: str) -> str:
    return f"rv:{int(gen)}:{role}"


def mint_review_invite(room: str, exp: int, gen: int, role: str, *, secret: str | None = None) -> str:
    """Review-room invite with a fixed expiry (deterministic: same state -> same code)."""
    secret = secret or os.environ["INVITE_SECRET"]
    if not room or "|" in room or len(room) > 200 or role not in REVIEW_ROLES:
        raise ValueError("invalid review invite")
    tag = _review_tag(gen, role)
    sig = hmac.new(secret.encode(), f"rv|{room}|{int(exp)}|{tag}".encode(), hashlib.sha256).digest()
    return ".".join((_b64u(room.encode("utf-8")), _b64u(str(int(exp)).encode("ascii")),
                     _b64u(tag.encode("ascii")), _b64u(sig)))


AGENT_CALL_ROLES = ("h", "o")


def mint_agent_call_invite(room: str, exp: int, role: str, *, secret: str | None = None) -> str:
    """Agent-call invite (agent_call.py) with a fixed expiry."""
    secret = secret or os.environ["INVITE_SECRET"]
    if not room or "|" in room or len(room) > 200 or role not in AGENT_CALL_ROLES:
        raise ValueError("invalid agent-call invite")
    tag = f"ac:{role}"
    sig = hmac.new(secret.encode(), f"ac|{room}|{int(exp)}|{tag}".encode(), hashlib.sha256).digest()
    return ".".join((_b64u(room.encode("utf-8")), _b64u(str(int(exp)).encode("ascii")),
                     _b64u(tag.encode("ascii")), _b64u(sig)))


OWNER_TAG = "ow"


def mint_owner_invite(room: str, exp: int, *, secret: str | None = None) -> str:
    """Owner-delegierte Einladung (Tag "ow") mit festem Ablauf. Nur für den angemeldeten
    Raum-Inhaber minten (server.py), nie für Gäste oder anonyme Anfragen."""
    secret = secret or os.environ["INVITE_SECRET"]
    if not room or "|" in room or len(room) > 200:
        raise ValueError("invalid owner invite")
    tag = OWNER_TAG
    sig = hmac.new(secret.encode(), f"ow|{room}|{int(exp)}|{tag}".encode(), hashlib.sha256).digest()
    return ".".join((_b64u(room.encode("utf-8")), _b64u(str(int(exp)).encode("ascii")),
                     _b64u(tag.encode("ascii")), _b64u(sig)))


@dataclass(frozen=True)
class InviteVerdict:
    valid: bool
    reason: str = ""
    room: str = ""
    exp: int = 0
    role: str = ""  # "" = classic invite; "h" / "o" = review-room or agent-call invite
    kind: str = ""  # "" = classic, "rv" = review room (review_room.py), "ac" = agent call,
    #                 "ow" = owner-delegated (Agent des Raum-Inhabers)


def verify_invite(code: str, expected_room: str, *, secret: str | None = None, now: int | None = None) -> InviteVerdict:
    """Constant-time verify. Returns verdict; never raises for bad input."""
    secret = secret or os.environ["INVITE_SECRET"]
    if code.count(".") == 3:
        return _verify_review_invite(code, expected_room, secret, now)
    try:
        parts = code.split(".")
        if len(parts) != 3:
            return InviteVerdict(False, "malformed")
        room = _b64u_decode(parts[0]).decode("utf-8")
        exp = int(_b64u_decode(parts[1]).decode("ascii"))
        sig = _b64u_decode(parts[2])
    except (ValueError, UnicodeDecodeError):
        return InviteVerdict(False, "malformed")

    expected_sig = hmac.new(secret.encode(), f"{room}|{exp}".encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expected_sig):
        return InviteVerdict(False, "bad signature")
    if room != expected_room:
        return InviteVerdict(False, "room mismatch", room=room, exp=exp)
    cur = now if now is not None else int(time.time())
    if cur > exp:
        return InviteVerdict(False, "expired", room=room, exp=exp)
    return InviteVerdict(True, "", room=room, exp=exp)


# Feste Klassen für die Logzeile "token 403" (server._mint): nie Einladung, Raum oder Identität.
_REASON_ENUM = {"malformed": "malformed", "bad signature": "bad_signature", "room mismatch": "room_mismatch",
                "expired": "expired", "revoked": "revoked"}


def reason_enum(reason: str) -> str:
    return _REASON_ENUM.get(reason, "other")


def invite_kind(code: str) -> str:
    """Art der Einladung aus ihrer Form, UNGEPRÜFT (nur für Logs): classic, ac_h, ac_o, rv, ow, malformed."""
    parts = (code or "").split(".")
    if len(parts) == 3:
        return "classic"
    if len(parts) != 4:
        return "malformed"
    try:
        tag = _b64u_decode(parts[2]).decode("ascii")
    except (ValueError, UnicodeDecodeError):
        return "malformed"
    if tag in ("ac:h", "ac:o"):
        return tag.replace(":", "_")
    if tag == OWNER_TAG:
        return "ow"
    if tag.startswith("rv:"):
        return "rv"
    return "malformed"

def _verify_review_invite(code: str, expected_room: str, secret: str, now: int | None) -> InviteVerdict:
    try:
        p_room, p_exp, p_tag, p_sig = code.split(".")
        room = _b64u_decode(p_room).decode("utf-8")
        exp = int(_b64u_decode(p_exp).decode("ascii"))
        tag = _b64u_decode(p_tag).decode("ascii")
        sig = _b64u_decode(p_sig)
    except (ValueError, UnicodeDecodeError):
        return InviteVerdict(False, "malformed")
    if tag.startswith("ac:"):
        return _verify_agent_call_invite(room, exp, tag, sig, expected_room, secret, now)
    if tag == OWNER_TAG:
        return _verify_owner_invite(room, exp, sig, expected_room, secret, now)
    try:
        kind, gen_s, role = tag.split(":")
        gen = int(gen_s)
    except ValueError:
        return InviteVerdict(False, "malformed")
    expected_sig = hmac.new(secret.encode(), f"rv|{room}|{exp}|{tag}".encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expected_sig):
        return InviteVerdict(False, "bad signature")
    if kind != "rv" or role not in REVIEW_ROLES:
        return InviteVerdict(False, "malformed")
    if room != expected_room:
        return InviteVerdict(False, "room mismatch", room=room, exp=exp)
    cur = now if now is not None else int(time.time())
    if cur > exp:
        return InviteVerdict(False, "expired", room=room, exp=exp)
    from . import review_room  # noqa: PLC0415  (spät: tokens bleibt ohne Review-DB importierbar)

    if not review_room.invite_current(room, gen, now=cur):  # rotiert/widerrufen, Lesefehler -> ungültig
        return InviteVerdict(False, "revoked", room=room, exp=exp)
    return InviteVerdict(True, "", room=room, exp=exp, role=role, kind="rv")


def _verify_agent_call_invite(room: str, exp: int, tag: str, sig: bytes, expected_room: str,
                              secret: str, now: int | None) -> InviteVerdict:
    expected_sig = hmac.new(secret.encode(), f"ac|{room}|{exp}|{tag}".encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expected_sig):
        return InviteVerdict(False, "bad signature")
    role = tag[3:]
    if role not in AGENT_CALL_ROLES:
        return InviteVerdict(False, "malformed")
    if room != expected_room:
        return InviteVerdict(False, "room mismatch", room=room, exp=exp)
    cur = now if now is not None else int(time.time())
    if cur > exp:
        return InviteVerdict(False, "expired", room=room, exp=exp)
    return InviteVerdict(True, "", room=room, exp=exp, role=role, kind="ac")


def _verify_owner_invite(room: str, exp: int, sig: bytes, expected_room: str,
                         secret: str, now: int | None) -> InviteVerdict:
    expected_sig = hmac.new(secret.encode(), f"ow|{room}|{exp}|{OWNER_TAG}".encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expected_sig):
        return InviteVerdict(False, "bad signature")
    if room != expected_room:
        return InviteVerdict(False, "room mismatch", room=room, exp=exp)
    cur = now if now is not None else int(time.time())
    if cur > exp:
        return InviteVerdict(False, "expired", room=room, exp=exp)
    return InviteVerdict(True, "", room=room, exp=exp, kind="ow")


# ----- Activity relay (helper sessions, Produktentscheidung 18.10.2026) ----------------

# Five parts, own prefix "ar|": never a valid invite (verify_invite takes 3 or 4 parts),
# never interchangeable with any other code. Grants exactly one thing: appending activity
# lines to the feed of the minting bridge/MCP session (`sid`, derived from its token hash).
#     <b64u(room)>.<b64u(exp)>.<b64u(sid)>.<b64u(label)>.<b64u(hmac_sig)>
# signed over "ar|<room>|<exp>|<sid>|<label>".


def relay_sid(token_hash: str) -> str:
    """Public id of a bridge session for relay tokens (not the token hash itself)."""
    return hashlib.sha256(f"relay|{token_hash}".encode()).hexdigest()[:32]


def mint_relay_token(room: str, exp: int, sid: str, label: str, *, secret: str | None = None) -> str:
    secret = secret or os.environ["INVITE_SECRET"]
    if (not room or "|" in room or len(room) > 200 or not sid or "|" in sid
            or not label or "|" in label or len(label) > 200):
        raise ValueError("invalid relay token")
    msg = f"ar|{room}|{int(exp)}|{sid}|{label}".encode()
    sig = hmac.new(secret.encode(), msg, hashlib.sha256).digest()
    return ".".join((_b64u(room.encode("utf-8")), _b64u(str(int(exp)).encode("ascii")),
                     _b64u(sid.encode("ascii")), _b64u(label.encode("utf-8")), _b64u(sig)))


@dataclass(frozen=True)
class RelayVerdict:
    valid: bool
    reason: str = ""   # "malformed" | "bad signature" | "expired"
    room: str = ""
    exp: int = 0
    sid: str = ""
    label: str = ""


def verify_relay_token(code: str, *, secret: str | None = None, now: int | None = None) -> RelayVerdict:
    """Constant-time verify of a relay token; never raises for bad input."""
    secret = secret or os.environ["INVITE_SECRET"]
    try:
        if not code or len(code) > 1024:
            return RelayVerdict(False, "malformed")
        p_room, p_exp, p_sid, p_label, p_sig = code.split(".")
        room = _b64u_decode(p_room).decode("utf-8")
        exp = int(_b64u_decode(p_exp).decode("ascii"))
        sid = _b64u_decode(p_sid).decode("ascii")
        label = _b64u_decode(p_label).decode("utf-8")
        sig = _b64u_decode(p_sig)
    except (ValueError, UnicodeDecodeError):
        return RelayVerdict(False, "malformed")
    if "|" in room or "|" in sid or "|" in label:
        return RelayVerdict(False, "malformed")
    expected = hmac.new(secret.encode(), f"ar|{room}|{exp}|{sid}|{label}".encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expected):
        return RelayVerdict(False, "bad signature")
    cur = now if now is not None else int(time.time())
    if cur > exp:
        return RelayVerdict(False, "expired", room=room, exp=exp, sid=sid, label=label)
    return RelayVerdict(True, "", room=room, exp=exp, sid=sid, label=label)


# ----- LiveKit JWT --------------------------------------------------------

class ReservedIdentity(ValueError):
    """LiveKit-Identität ist dem Server vorbehalten (Kanban)."""


class ReservedRoom(ReservedIdentity):
    """Raumname ist der Abnahme vorbehalten (Präfix abn-, abnahme_role.py). Wie ReservedIdentity: 400."""


_RESERVED_IDENT = re.compile(r"^kanban([._-].*)?$", re.IGNORECASE)


def mint_livekit_token(
    *,
    api_key: str,
    api_secret: str,
    room: str,
    identity: str,
    can_publish: bool = True,
    can_subscribe: bool = True,
    ttl_seconds: int = 3600,
    agent_name: str | None = os.environ.get("VOICEHOOK_DISPATCH_AGENT", "voice-ai"),
    now: int | None = None,
    name: str | None = None,
    attributes: dict[str, str] | None = None,
    agent_metadata: str = "",
) -> str:
    """Mint a LiveKit JWT (HS256) for joining `room` as `identity`.

    `agent_name` adds a `roomConfig.agents=[{agentName}]` claim → LiveKit
    auto-dispatches that worker on participant join (no separate
    AgentDispatchService.CreateDispatch needed). Pass `None` to mint a plain
    join-only token (e.g. for an operator peer).

    `agent_metadata` travels with that dispatch as job metadata (live: chosen voice).

    `name` / `attributes` become the LiveKit `name` / `attributes` claims →
    visible to every peer as participant.name / participant.attributes (the
    web presence chip shows the operator's self-reported name + model).
    """
    import json

    if _RESERVED_IDENT.match(identity or ""):
        raise ReservedIdentity("identity reserved")
    from . import abnahme_role  # noqa: PLC0415

    # Einzige Stelle, an der ein Teilnehmer Zugang zu einem Raum bekommt (Team 07.12., L1 und L2):
    # außerhalb der Abnahme nie ein Raum mit dem Präfix abn- (der echte Worker lehnte ihn ab, der Call bliebe
    # ohne Delta); in der Abnahme nie ein Raum ohne das Präfix (die Kopie kennt echte Raumnamen).
    if abnahme_role.reserved_for_abnahme(room):
        raise ReservedRoom("room name reserved")
    abnahme_role.room_guard(room, "join-token")
    nbf = (now if now is not None else int(time.time())) - 30
    exp = nbf + 30 + ttl_seconds
    header = {"alg": "HS256", "typ": "JWT"}
    payload: dict = {
        "iss": api_key,
        "sub": identity,
        "nbf": nbf,
        "exp": exp,
        "video": {
            "room": room,
            "roomJoin": True,
            "canPublish": can_publish,
            "canSubscribe": can_subscribe,
            "canPublishData": True,
        },
    }
    if agent_name:
        agent: dict = {"agentName": agent_name}
        if agent_metadata:  # RoomAgentDispatch.metadata -> JobContext.job.metadata
            agent["metadata"] = agent_metadata
        payload["roomConfig"] = {"agents": [agent]}
    if name:
        payload["name"] = name
    if attributes:
        payload["attributes"] = dict(attributes)
    h_b64 = _b64u(json.dumps(header, separators=(",", ":")).encode())
    p_b64 = _b64u(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(api_secret.encode(), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64u(sig)}"


def verify_livekit_token(jwt: str, *, api_key: str, api_secret: str,
                         now: int | None = None) -> dict | None:
    """Claims eines selbst ausgestellten LiveKit-JWT (HS256, mint_livekit_token) oder None:
    Signatur, Aussteller (api_key), nbf/exp. Wirft nie. Dient als Nachweis eines direkt
    verbundenen Operators (CLI WebRTC) gegenüber /api/helper/credential."""
    import json

    try:
        if not jwt or len(jwt) > 8192 or not api_key or not api_secret:
            return None
        h_b64, p_b64, s_b64 = jwt.split(".")
        header = json.loads(_b64u_decode(h_b64))
        if not isinstance(header, dict) or header.get("alg") != "HS256":
            return None
        expected = hmac.new(api_secret.encode(), f"{h_b64}.{p_b64}".encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64u_decode(s_b64), expected):
            return None
        claims = json.loads(_b64u_decode(p_b64))
    except (ValueError, UnicodeError, TypeError):
        return None
    if not isinstance(claims, dict) or claims.get("iss") != api_key:
        return None
    cur = now if now is not None else int(time.time())
    try:
        if int(claims.get("exp", 0)) < cur or int(claims.get("nbf", 0)) > cur + 60:
            return None
    except (TypeError, ValueError):
        return None
    return claims


# ----- Helfer-Pump (CLI WebRTC als Haupt-Agent, Produktentscheidung 19.10.2026) ---------
# Fünf Teile, eigenes Präfix "hp|": nie eine Einladung, nie ein Relay-Token. Weist den direkt
# verbundenen Haupt-Agenten (room, identity) gegenüber /api/helper/pump* aus; sid = Kennung
# seiner Helfer-Tokens. Zustandslos prüfbar: nach einem Neustart baut der Server den Hub
# daraus wieder auf, die Helfer-Tokens bleiben gültig.
#     <b64u(room)>.<b64u(exp)>.<b64u(identity)>.<b64u(sid)>.<b64u(hmac_sig)>


def mint_pump_token(room: str, exp: int, identity: str, sid: str, *, secret: str | None = None) -> str:
    secret = secret or os.environ["INVITE_SECRET"]
    if (not room or "|" in room or len(room) > 200 or not identity or "|" in identity
            or len(identity) > 200 or not sid or "|" in sid):
        raise ValueError("invalid pump token")
    msg = f"hp|{room}|{int(exp)}|{identity}|{sid}".encode()
    sig = hmac.new(secret.encode(), msg, hashlib.sha256).digest()
    return ".".join((_b64u(room.encode("utf-8")), _b64u(str(int(exp)).encode("ascii")),
                     _b64u(identity.encode("utf-8")), _b64u(sid.encode("ascii")), _b64u(sig)))


@dataclass(frozen=True)
class PumpVerdict:
    valid: bool
    reason: str = ""
    room: str = ""
    exp: int = 0
    identity: str = ""
    sid: str = ""


def verify_pump_token(code: str, *, secret: str | None = None, now: int | None = None) -> PumpVerdict:
    """Constant-time verify of a pump token; never raises for bad input."""
    secret = secret or os.environ["INVITE_SECRET"]
    try:
        if not code or len(code) > 1024:
            return PumpVerdict(False, "malformed")
        p_room, p_exp, p_ident, p_sid, p_sig = code.split(".")
        room = _b64u_decode(p_room).decode("utf-8")
        exp = int(_b64u_decode(p_exp).decode("ascii"))
        ident = _b64u_decode(p_ident).decode("utf-8")
        sid = _b64u_decode(p_sid).decode("ascii")
        sig = _b64u_decode(p_sig)
    except (ValueError, UnicodeDecodeError):
        return PumpVerdict(False, "malformed")
    if "|" in room or "|" in ident or "|" in sid:
        return PumpVerdict(False, "malformed")
    expected = hmac.new(secret.encode(), f"hp|{room}|{exp}|{ident}|{sid}".encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expected):
        return PumpVerdict(False, "bad signature")
    if (now if now is not None else int(time.time())) > exp:
        return PumpVerdict(False, "expired", room=room, exp=exp, identity=ident, sid=sid)
    return PumpVerdict(True, "", room=room, exp=exp, identity=ident, sid=sid)
