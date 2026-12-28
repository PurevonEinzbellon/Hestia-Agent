"""M5B paired identity is independent of the production Mac command endpoint."""

import asyncio
import ipaddress
import json
from unittest.mock import Mock

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from hestia_core.adapters.lan import Channel, fingerprint, identity, subnet, verify
from hestia_core.application.pairing import Candidate, Pairing
from hestia_core.lan_main import sample as isolated_sample


class Clock:
    now = 10.0

    def __call__(self) -> float:
        return self.now


def candidate(pairing: Pairing) -> Candidate:
    pending = pairing.candidate
    assert pending is not None
    return pending


def request(
    key: ec.EllipticCurvePrivateKey, pin: str, nonce: str, verb: str, argument: str = "-"
) -> bytes:
    proof = f"H5B1 {pin} {nonce} {verb} {argument}".encode()
    signature = key.sign(proof, ec.ECDSA(hashes.SHA256())).hex()
    public = (
        key.public_key()
        .public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        .hex()
    )
    return f"{verb} {argument} {public} {signature}\n".encode()


def test_ticket_is_single_use_dual_confirm_and_revocable() -> None:
    clock = Clock()
    writes: list[str | None] = []
    pairing = Pairing(None, writes.append, clock)
    key = ec.generate_private_key(ec.SECP256R1())
    peer = fingerprint(key.public_key())
    ticket = pairing.issue()

    assert pairing.join(peer, "0" * 64) == "denied"
    assert pairing.join(peer, ticket) == "verify " + candidate(pairing).attempt
    attempt = candidate(pairing).attempt
    assert pairing.join(peer, ticket) == "denied"
    assert pairing.access(peer) == "denied"
    assert pairing.confirm(attempt, phone=peer) == "waiting"
    assert pairing.access(peer) == "waiting"
    assert pairing.confirm(attempt, phone=None) == "waiting"
    assert pairing.confirm(attempt, phone=peer) == "paired"
    assert pairing.access(peer) == "paired"
    assert writes == [peer]
    assert pairing.revoke("0" * 64) == "denied"
    assert pairing.revoke(peer) == "revoked"
    assert pairing.access(peer) == "denied"
    assert writes == [peer, None]


def test_attempt_expires_and_mac_consent_is_required() -> None:
    clock = Clock()
    pairing = Pairing(None, lambda _: None, clock)
    key = ec.generate_private_key(ec.SECP256R1())
    peer = fingerprint(key.public_key())
    ticket = pairing.issue()
    attempt = pairing.join(peer, ticket).removeprefix("verify ")
    assert pairing.confirm("0" * 32, phone=None) == "denied"
    assert pairing.confirm(attempt, phone=peer) == "waiting"
    clock.now += 120
    assert pairing.confirm(attempt, phone=None) == "denied"
    assert pairing.access(peer) == "denied"


def test_network_and_fingerprint_are_strict() -> None:
    network = ipaddress.IPv4Network(subnet("192.168.5.5", "255.255.255.0"))
    assert network == ipaddress.IPv4Network("192.168.5.0/24")
    for address, mask in (
        ("8.8.8.8", "255.255.255.0"),
        ("192.168.5.5", "255.0.0.0"),
        ("192.168.5.0", "255.255.255.0"),
        ("192.168.5.5", "0.0.0.0"),
    ):
        with pytest.raises(ValueError):
            subnet(address, mask)


def test_challenge_signature_and_peer_spki_are_bound() -> None:
    mac = ec.generate_private_key(ec.SECP256R1())
    mac_pin = fingerprint(mac.public_key())
    phone = ec.generate_private_key(ec.SECP256R1())
    peer = verify(request(phone, mac_pin, "a" * 64, "read"), mac_pin, "a" * 64)[0]
    assert peer == fingerprint(phone.public_key())
    with pytest.raises(InvalidSignature):
        verify(request(phone, mac_pin, "a" * 64, "read"), mac_pin, "b" * 64)
    with pytest.raises(InvalidSignature):
        verify(request(phone, "b" * 64, "a" * 64, "read"), mac_pin, "a" * 64)
    stale_ticket = "0" * 64
    assert (
        verify(request(phone, mac_pin, "a" * 64, "join", stale_ticket), mac_pin, "a" * 64)[2]
        == stale_ticket
    )


def test_tls_channel_does_not_replay_ticket_or_serve_after_revoke() -> None:
    clock = Clock()
    pairing = Pairing(None, lambda _: None, clock)
    mac = ec.generate_private_key(ec.SECP256R1())
    pin = fingerprint(mac.public_key())
    phone = ec.generate_private_key(ec.SECP256R1())
    peer = fingerprint(phone.public_key())
    ticket = pairing.issue()
    attempt = pairing.join(peer, ticket).removeprefix("verify ")
    sample = b'{"kind":"status_projection","client":"android","tasks":[]}'
    reads: list[int] = []
    channel = Channel(
        pairing,
        pin,
        ipaddress.IPv4Network("192.168.5.0/24"),
        sample,
        lambda: reads.append(channel.reads),
    )

    assert channel.reply(request(phone, pin, "a" * 64, "confirm", attempt), "a" * 64) == b"waiting"
    assert channel.reply(request(phone, pin, "b" * 64, "read"), "b" * 64) == b"waiting"
    assert pairing.confirm(attempt, phone=None) == "waiting"
    assert channel.reply(request(phone, pin, "f" * 64, "confirm", attempt), "f" * 64) == b"paired"
    assert channel.reply(request(phone, pin, "c" * 64, "read"), "c" * 64) == b"sample " + sample
    assert reads == [0, 0, 0, 1]
    assert channel.reply(request(phone, pin, "d" * 64, "revoke"), "d" * 64) == b"revoked"
    assert channel.reply(request(phone, pin, "e" * 64, "read"), "e" * 64) == b"denied"
    assert channel.reads == 1


def test_restart_recovers_pairing_without_sending_a_sample_or_granting_again() -> None:
    phone = ec.generate_private_key(ec.SECP256R1())
    other = ec.generate_private_key(ec.SECP256R1())
    peer = fingerprint(phone.public_key())
    writes: list[str | None] = []
    pairing = Pairing(peer, writes.append, Clock())
    pin = "f" * 64
    channel = Channel(
        pairing, pin, ipaddress.IPv4Network("192.168.5.0/24"), b"sample", lambda: None
    )
    assert channel.reply(request(phone, pin, "a" * 64, "status"), "a" * 64) == b"paired"
    assert channel.reply(request(other, pin, "b" * 64, "status"), "b" * 64) == b"denied"
    assert channel.reads == 0 and not writes
    assert pairing.revoke(peer) == "revoked"
    assert channel.reply(request(phone, pin, "c" * 64, "status"), "c" * 64) == b"denied"
    assert channel.reads == 0 and writes == [None]


def test_tls_server_identity_is_ecdh_capable_and_pinned() -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    der = key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    context, pin = identity(der)
    assert context.minimum_version.name == "TLSv1_2"
    assert pin == fingerprint(key.public_key())


def test_repeat_after_lost_paired_reply_is_bound_to_attempt_and_device() -> None:
    clock = Clock()
    writes: list[str | None] = []
    pairing = Pairing(None, writes.append, clock)
    peer = "a" * 64
    attempt = pairing.join(peer, pairing.issue()).removeprefix("verify ")
    assert pairing.confirm(attempt, phone=None) == "waiting"
    assert pairing.confirm(attempt, phone=peer) == "paired"  # drop this frame
    clock.now += 130
    assert pairing.confirm(attempt, phone=peer) == "paired"
    assert pairing.confirm("b" * 32, phone=peer) == "denied"
    assert pairing.confirm(attempt, phone="b" * 64) == "denied"
    assert pairing.confirm(attempt, phone=None) == "denied"
    assert writes == [peer]
    assert pairing.revoke(peer) == "revoked"
    assert pairing.confirm(attempt, phone=peer) == "denied"
    second = pairing.join(peer, pairing.issue()).removeprefix("verify ")
    assert second != attempt and pairing.confirm(attempt, phone=peer) == "denied"
    assert pairing.confirm(second, phone=peer) == "waiting"


@pytest.mark.asyncio
async def test_commit_then_disconnect_at_the_stream_boundary_and_reopen() -> None:
    """Run the actual framed handler and isolated Core; no listener or device storage."""
    writes: list[str | None] = []
    phone = ec.generate_private_key(ec.SECP256R1())
    peer = fingerprint(phone.public_key())
    pin = "f" * 64
    network = ipaddress.IPv4Network("192.168.5.0/24")
    sample = await isolated_sample()
    pairing = Pairing(None, writes.append, Clock())
    channel = Channel(pairing, pin, network, sample, lambda: None)
    challenges: set[str] = set()

    async def exchange(verb: str, argument: str = "-", *, lose: bool = False) -> bytes:
        reader = asyncio.StreamReader(limit=512)
        writer = Mock(spec=asyncio.StreamWriter)
        writer.get_extra_info.return_value = ("192.168.5.8", 51000)
        frames: list[bytes] = []

        def receive(frame: bytes) -> None:
            if frame.startswith(b"H5B1 "):
                nonce = frame[5:-1].decode("ascii")
                assert len(nonce) == 64 and nonce not in challenges
                challenges.add(nonce)
                reader.feed_data(request(phone, pin, nonce, verb, argument))
                reader.feed_eof()
            elif lose:
                assert frame == b"paired\n" and writes == [peer]
                raise ConnectionResetError("synthetic: response lost after commit")
            else:
                frames.append(frame)

        writer.write.side_effect = receive
        await channel.handle(reader, writer)
        writer.close.assert_called_once()
        assert not channel.connections and writer.write.call_count == 2
        assert len(frames) == (0 if lose else 1)
        return b"".join(frames).removesuffix(b"\n")

    response = await exchange("join", pairing.issue())
    assert response.startswith(b"verify ")
    attempt = response[7:].decode("ascii")
    assert pairing.confirm(attempt, phone=None) == "waiting"
    assert await exchange("confirm", attempt, lose=True) == b""
    assert await exchange("confirm", attempt) == b"paired"
    assert writes == [peer] and channel.reads == 0
    channel = Channel(
        Pairing(writes[0], writes.append, Clock()), pin, network, sample, lambda: None
    )
    assert await exchange("confirm", attempt) == b"denied"
    assert await exchange("status") == b"paired"
    assert writes == [peer] and channel.reads == 0
    result = await exchange("read")
    assert result == b"sample " + sample
    [task] = json.loads(sample)["tasks"]
    assert task["title"] == "M5B Core 连通测试" and task["target"].startswith("m5b-")
    assert task["handoff_owner"] == "mac" and not task["handoff_pending"]
    assert await exchange("revoke") == b"revoked"
    assert await exchange("status") == await exchange("read") == b"denied"
    assert channel.reads == 1 and writes == [peer, None]
