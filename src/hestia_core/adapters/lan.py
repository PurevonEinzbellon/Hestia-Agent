"""M5B: pin the Mac over TLS, verify an Android Keystore signature per connection."""

import asyncio
import hashlib
import ipaddress
import json
import re
import secrets
import ssl
import tempfile
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from hestia_core.application.pairing import Pairing
from hestia_core.application.reconciliation import Reconciliation

PRIVATE = tuple(ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
REQUEST = re.compile(
    rb"(join|confirm|status|read|revoke|sync|saved|act|registered|verify) ([a-z0-9.-]{1,160}) ([0-9a-f]{182}) ([0-9a-f]{16,144})\n"
)


def subnet(address: str, mask: str) -> ipaddress.IPv4Network:
    interface = ipaddress.IPv4Interface(f"{address}/{mask}")
    net = interface.network
    if not any(net.subnet_of(block) for block in PRIVATE) or interface.ip in (
        net.network_address,
        net.broadcast_address,
    ):
        raise ValueError("private_lan_required")
    return net


def fingerprint(key: ec.EllipticCurvePublicKey) -> str:
    return hashlib.sha256(
        key.public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    ).hexdigest()


def identity(der: bytes) -> tuple[ssl.SSLContext, str]:
    key = serialization.load_der_private_key(der, password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("invalid_mac_identity")
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Hestia M5B")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.set_ciphers(
        "ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-ECDSA-CHACHA20-POLY1305"
    )
    context.options |= ssl.OP_NO_TICKET
    with tempfile.TemporaryDirectory() as work:
        # Python's SSLContext needs a file; only ever stage an encrypted key.
        password = secrets.token_bytes(32).hex().encode()
        pem = Path(work) / "server.pem"
        pem.write_bytes(
            cert.public_bytes(serialization.Encoding.PEM)
            + key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.BestAvailableEncryption(password),
            )
        )
        context.load_cert_chain(pem, password=password)
    return context, fingerprint(key.public_key())


def verify(request: bytes, pin: str, challenge: str) -> tuple[str, str, str]:
    match = REQUEST.fullmatch(request)
    if not match:
        raise ValueError("invalid_request")
    verb, argument, spki, signature = (field.decode("ascii") for field in match.groups())
    if (
        verb == "join"
        and not re.fullmatch("[0-9a-f]{64}", argument)
        or verb == "confirm"
        and not re.fullmatch("[0-9a-f]{32}", argument)
        or verb in ("status", "read", "revoke")
        and argument != "-"
    ):
        raise ValueError("invalid_argument")
    key = serialization.load_der_public_key(bytes.fromhex(spki))
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("invalid_peer")
    proof = f"H5B1 {pin} {challenge} {verb} {argument}".encode()
    key.verify(bytes.fromhex(signature), proof, ec.ECDSA(hashes.SHA256()))
    return fingerprint(key), verb, argument


class Channel:
    def __init__(
        self,
        pairing: Pairing,
        pin: str,
        network: ipaddress.IPv4Network,
        sample: bytes,
        changed: Callable[[], None],
        business: Reconciliation | None = None,
    ) -> None:
        self.pairing = pairing
        self.pin = pin
        self.network = network
        self.sample = sample
        self.changed = changed
        self.business = business
        self.reads = 0
        self.connections: set[asyncio.StreamWriter] = set()
        self.closed = False

    def close(self) -> None:
        # TLS handshakes can finish after the listening socket is closed.
        self.closed = True
        for writer in tuple(self.connections):
            writer.close()

    def reply(self, request: bytes, nonce: str) -> bytes:
        peer, verb, arg = verify(request, self.pin, nonce)
        if verb == "join":
            result = self.pairing.join(peer, arg)
        elif verb == "confirm":
            result = self.pairing.confirm(arg, phone=peer)
        elif verb == "revoke":
            result = self.pairing.revoke(peer)
        elif verb == "status":
            # A Mac restart forgets attempt IDs but not the approved installation.
            # This query cannot finish a pairing, fetch a sample or extend consent.
            return self.pairing.access(peer).encode()
        elif verb == "read":
            result = self.pairing.access(peer)
            if result == "paired":
                self.reads += 1
                self.changed()
                return b"sample " + self.sample
        else:
            raise ValueError("not_sample_protocol")
        if result != "denied":
            self.changed()
        return result.encode()

    async def business_reply(self, request: bytes, nonce: str) -> bytes:
        peer, verb, arg = verify(request, self.pin, nonce)
        grant = self.pairing.completed_attempt

        def authorized() -> bool:
            return (
                not self.closed
                and self.pairing.peer == peer
                and self.pairing.completed_attempt == grant
            )

        if not authorized():
            return b"denied"
        if not self.business:
            return b"disabled"
        try:
            result = await self.business.exchange(peer, verb, arg, authorized)
        except PermissionError:
            return b"denied" if not authorized() else b"unavailable"
        except ValueError:
            return b"unavailable"
        if not authorized():
            return b"denied"
        if not result:
            return b"empty"
        if verb != "sync":
            self.changed()
        return b"event " + json.dumps(asdict(result), separators=(",", ":")).encode()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            address = writer.get_extra_info("peername")
            if (
                self.closed
                or not address
                or ipaddress.IPv4Address(address[0]) not in self.network
                or len(self.connections) >= 12
            ):
                return
            self.connections.add(writer)
            async with asyncio.timeout(6):
                nonce = secrets.token_hex(32)
                writer.write(f"H5B1 {nonce}\n".encode())
                await writer.drain()
                request = await reader.readline()
                if self.closed:
                    return
                # Both paths recheck authority after their final suspension.
                try:
                    if request.startswith(
                        (b"sync ", b"saved ", b"act ", b"registered ", b"verify ")
                    ):
                        result = await self.business_reply(request, nonce)
                    else:
                        result = self.reply(request, nonce)
                except ValueError, InvalidSignature:
                    result = b"denied"
                if self.closed:
                    return
                writer.write(result + b"\n")
                await writer.drain()
        except OSError, TimeoutError, ValueError:
            pass
        finally:
            self.connections.discard(writer)
            writer.close()

    async def listen(self, host: str, port: int, context: ssl.SSLContext) -> asyncio.Server:
        return await asyncio.start_server(
            self.handle,
            host,
            port,
            ssl=context,
            limit=512,
            ssl_handshake_timeout=4,
            ssl_shutdown_timeout=1,
            backlog=16,
        )
