"""Synthetic rail. Its explicit alias commits independently of application work."""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from uuid import UUID, uuid4, uuid5

from django.db import connections, transaction
from django.utils import timezone


@dataclass(frozen=True)
class Transfer:
    operation_id: UUID
    scope: UUID
    source: UUID
    destination: UUID
    amount_paise: int
    requested_at: datetime
    currency: str = "INR"
    direction: str = "outbound"

    @property
    def fingerprint(self):
        fields = [self.operation_id, self.scope, self.source, self.destination, self.amount_paise,
                  self.currency, self.direction, self.requested_at.isoformat()]
        return hashlib.sha256(json.dumps(fields, default=str, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class Movement:
    operation_id: UUID
    reference: UUID
    scope: UUID
    position: int
    source: UUID
    destination: UUID
    amount_paise: int
    currency: str
    direction: str
    settled_at: datetime


@dataclass(frozen=True)
class Outcome:
    status: str
    fingerprint: str = ""
    reason: str | None = None
    movement: Movement | None = None


class ConflictingRequest(Exception):
    pass


def lender_account(scope):
    return uuid5(scope, "duespan-simulated-lender")


MOVEMENT_FIELDS = (
    "operation_id, reference, scope, position, source, destination, amount_paise, currency, direction, settled_at"
)


def _lookup(cursor, operation_id):
    cursor.execute("SELECT status, fingerprint, reason FROM rail.operation WHERE id = %s", [operation_id])
    row = cursor.fetchone()
    if row is None:
        return Outcome("inconclusive")
    status, fingerprint, reason = row
    cursor.execute(f"SELECT {MOVEMENT_FIELDS} FROM rail.movement WHERE operation_id = %s", [operation_id])
    movement = cursor.fetchone()
    return Outcome(status, fingerprint, reason, Movement(*movement) if movement else None)


def _set_budget(cursor, deadline):
    if deadline is None:
        return
    milliseconds = int((deadline - monotonic()) * 1000)
    if milliseconds < 1:
        raise TimeoutError("The simulator attempt budget was exhausted.")
    cursor.execute("SELECT set_config('transaction_timeout', %s, true), set_config('statement_timeout', %s, true)",
                   [str(milliseconds), str(milliseconds)])


def lookup_v1(operation_id, *, deadline=None):
    with transaction.atomic(using="rail", durable=True), connections["rail"].cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        _set_budget(cursor, deadline)
        return _lookup(cursor, operation_id)


def _reject(cursor, request, reason):
    cursor.execute("INSERT INTO rail.operation (id, fingerprint, status, reason) VALUES (%s, %s, %s, %s)",
                   [request.operation_id, request.fingerprint, "definitively_failed", reason])
    return Outcome("definitively_failed", request.fingerprint, reason)


def submit_v1(request, *, deadline=None):
    with transaction.atomic(using="rail", durable=True), connections["rail"].cursor() as cursor:
        _set_budget(cursor, deadline)
        cursor.execute("SELECT position FROM rail.cursor WHERE scope = %s FOR UPDATE", [request.scope])
        position = cursor.fetchone()
        if position is None:
            return Outcome("inconclusive")
        previous = _lookup(cursor, request.operation_id)
        if previous.status != "inconclusive":
            if previous.fingerprint != request.fingerprint:
                raise ConflictingRequest
            return previous
        cursor.execute("SELECT id, scope, kind, balance_paise FROM rail.account WHERE id IN (%s, %s) ORDER BY id FOR UPDATE",
                       [request.source, request.destination])
        accounts = {row[0]: row[1:] for row in cursor.fetchall()}
        source, destination = accounts.get(request.source), accounts.get(request.destination)
        sides = {"outbound": ("lender", "borrower"), "inbound": ("borrower", "lender")}
        if (request.currency != "INR" or request.direction not in sides
                or not 0 < request.amount_paise <= 9_007_199_254_740_991
                or not source or source[:2] != (request.scope, sides[request.direction][0])
                or not destination or destination[:2] != (request.scope, sides[request.direction][1])):
            return _reject(cursor, request, "INVALID_RAIL_ACCOUNTS")
        if source[2] < request.amount_paise:
            return _reject(cursor, request, "INSUFFICIENT_SIMULATED_FUNDS")
        cursor.execute("UPDATE rail.account SET balance_paise = balance_paise - %s WHERE id = %s",
                       [request.amount_paise, request.source])
        cursor.execute("UPDATE rail.account SET balance_paise = balance_paise + %s WHERE id = %s",
                       [request.amount_paise, request.destination])
        cursor.execute("UPDATE rail.cursor SET position = position + 1 WHERE scope = %s RETURNING position",
                       [request.scope])
        movement = Movement(request.operation_id, uuid4(), request.scope, cursor.fetchone()[0], request.source,
                            request.destination, request.amount_paise, "INR", request.direction, timezone.now())
        cursor.execute("INSERT INTO rail.operation (id, fingerprint, status) VALUES (%s, %s, 'confirmed')",
                       [request.operation_id, request.fingerprint])
        cursor.execute(f"INSERT INTO rail.movement ({MOVEMENT_FIELDS}) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                       list(vars(movement).values()))
        return Outcome("confirmed", request.fingerprint, movement=movement)


def statement_v1(scope_ref, *, cutoff=None, after_position=0, limit=100):
    if not 1 <= limit <= 100 or after_position < 0:
        raise ValueError("Invalid statement page.")
    with transaction.atomic(using="rail", durable=True), connections["rail"].cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cursor.execute("SELECT position FROM rail.cursor WHERE scope = %s", [scope_ref])
        head = cursor.fetchone()
        if head is None or (cutoff is None and after_position):
            raise ValueError("Statement scope or cutoff unavailable.")
        cutoff = head[0] if cutoff is None else cutoff
        if not after_position <= cutoff <= head[0]:
            raise ValueError("Invalid statement cutoff.")
        cursor.execute(f"""SELECT {MOVEMENT_FIELDS} FROM rail.movement
                        WHERE scope = %s AND position > %s AND position <= %s ORDER BY position LIMIT %s""",
                       [scope_ref, after_position, cutoff, limit])
        entries = [Movement(*row) for row in cursor.fetchall()]
        through = entries[-1].position if entries else after_position
        if through != min(after_position + limit, cutoff) or any(
            row.position != after_position + i for i, row in enumerate(entries, 1)
        ):
            raise ValueError("Statement has a position gap.")
        return {"scope_ref": scope_ref, "cutoff": cutoff, "complete_through": through,
                "entries": entries, "next_position": through if through < cutoff else None}
