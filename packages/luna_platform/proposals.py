"""What Luna may propose, and how a person confirms it.

A kind says who may confirm it, how its arguments read as a card, and what confirming does. Add one with
`register`; the conversation, the card on the page and the confirmation need no change.
"""

from __future__ import annotations

import hmac
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import ValidationError

from luna_domain.algorithms import CATALOG
from luna_domain.assistant import Card, CardLine, RunCommand, RunSetup, WorkflowDraft, digest
from luna_domain.contracts import Role, Strict, TaskType
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import REGISTRY
from luna_domain.receipts import TERMINAL_RUN

from .commands import command_run
from .conversations import emit
from .db import Row, audit
from .identity import EDIT, Principal, require
from .reads import RUN_LIST, create_draft
from .runs import _check_contracts, dataset_version, one, start_run, tenant_policy
from .studio import WORSE, TrainingRequest, chosen_goal, start_training

HOURS = 24


@dataclass(frozen=True)
class Kind:
    name: str
    roles: tuple[Role, ...]
    arguments: type[Strict]
    card: Callable[[Any, Principal, Any], Card]  # checks the arguments as well, and raises when they cannot work
    execute: Callable[[Any, Principal, Any, str], Row]  # returns {"kind", "id", "label"}, a link for the page


KINDS: dict[str, Kind] = {}


def register(kind: Kind) -> None:
    if kind.name in KINDS:
        raise ValueError(f"{kind.name} is already registered")
    KINDS[kind.name] = kind


def propose(conn: Any, principal: Principal, conversation_id: str, message_id: str, name: str, arguments: Strict) -> Row:
    kind = KINDS[name]
    require(principal, *kind.roles)
    card = kind.card(conn, principal, arguments)
    body = arguments.model_dump(mode="json")
    row = conn.execute(
        "INSERT INTO proposals (tenant_id, conversation_id, message_id, user_id, kind, arguments, digest, card, expires_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now() + make_interval(hours => %s)) RETURNING *",
        (principal.tenant_id, conversation_id, message_id, principal.user_id, name, Jsonb(body), digest(name, body, principal.user_id, conversation_id),
         Jsonb(card.model_dump(mode="json")), HOURS)).fetchone()
    emit(conn, message_id, "proposal", {"id": str(row["id"])})
    return row


def _open(conn: Any, principal: Principal, proposal_id: UUID | str) -> Row:
    row = one(conn.execute("SELECT *, expires_at < now() AS expired FROM proposals WHERE id = %s AND tenant_id = %s AND user_id = %s FOR UPDATE",
                           (proposal_id, principal.tenant_id, principal.user_id)).fetchone(), "suggestion")
    if row["status"] != "open":
        raise LunaError(ErrorCode.CONFLICT, "This was already decided.")
    return row


def confirm(conn: Any, principal: Principal, proposal_id: UUID | str, seen: str) -> Row:
    """Do exactly what the card said, once. If it fails, nothing changed and the card stays open."""
    row = _open(conn, principal, proposal_id)
    if row["expired"]:
        raise LunaError(ErrorCode.CAPABILITY_EXPIRED, "This suggestion is more than a day old. Ask Luna again.")
    stored = digest(row["kind"], row["arguments"], principal.user_id, str(row["conversation_id"]))
    if not (hmac.compare_digest(stored, row["digest"]) and hmac.compare_digest(row["digest"].encode(), seen.encode())):
        raise LunaError(ErrorCode.CONFLICT, "This suggestion is not the one you were shown. Reload the page.")
    kind = KINDS.get(row["kind"])
    if kind is None:
        raise LunaError(ErrorCode.CONFLICT, "This kind of suggestion is no longer available.")
    require(principal, *kind.roles)
    try:
        arguments = kind.arguments.model_validate(row["arguments"])
    except ValidationError:
        raise LunaError(ErrorCode.CONFLICT, "This suggestion was made by an earlier version. Ask Luna again.") from None
    result = kind.execute(conn, principal, arguments, str(row["id"]))
    audit(conn, principal.tenant_id, principal.user_id, "proposal.confirm", "proposal", row["id"], {"kind": row["kind"], "digest": row["digest"], "result": str(result["id"])})
    return conn.execute("UPDATE proposals SET status = 'confirmed', decided_at = now(), result = %s WHERE id = %s RETURNING *",
                        (Jsonb({k: str(v) for k, v in result.items()}), row["id"])).fetchone()


def decline(conn: Any, principal: Principal, proposal_id: UUID | str) -> Row:
    row = _open(conn, principal, proposal_id)
    audit(conn, principal.tenant_id, principal.user_id, "proposal.decline", "proposal", row["id"], {"kind": row["kind"]})
    return conn.execute("UPDATE proposals SET status = 'declined', decided_at = now() WHERE id = %s RETURNING *", (row["id"],)).fetchone()


# --- starting a run ---------------------------------------------------------------------------

def _line(label: str, value: Any) -> list[CardLine]:
    return [CardLine(label=label, value=str(value))] if value not in (None, "", [], {}) else []


def _run_card(conn: Any, principal: Principal, setup: RunSetup) -> Card:
    version = dataset_version(conn, principal.tenant_id, setup.dataset_version_id)
    if version["status"] != "ready":
        raise LunaError(ErrorCode.CONFLICT, "This dataset is not ready to analyze.")
    _check_contracts(setup, version["inspection"]["columns"])
    policy = tenant_policy(conn, principal.tenant_id)
    data, goal = setup.data_contract, setup.prediction_contract
    lines = _line("Data", f"{version['dataset_name']}, version {version['number']}")
    lines += _line("Goal", (f"Predict {goal.target_column}" if goal.target_column else goal.title) if goal else "Describe the data: quality, patterns and gaps")
    warnings = []
    if goal:
        lines += _line("One prediction is for", goal.prediction_unit) + _line("Counts as yes", goal.positive_label) + _line("Counts as no", ", ".join(goal.negative_labels))
        lines += _line("Prediction is made on", goal.prediction_time_column) + _line("Fields known by then", ", ".join(goal.feature_columns)) + _line("Keep together", goal.group_column)
        if not policy.allow_training:
            warnings.append("Your organization's rules do not allow training, so this run would only describe the data.")
        if goal.task is TaskType.BINARY and not goal.negative_labels:
            warnings.append("If the outcome has more than two values, say which ones mean no. Otherwise no model is trained.")
    lines += _line("Each event is identified by", data.event_id_column) + _line("Order of events", data.order_column)
    lines += _line("How dates are read", ", ".join(f"{c}: {'day' if o == 'day_first' else 'month'} first" for c, o in data.date_order.items()))
    lines += _line("Units", ", ".join(f"{c}: {u}" for c, u in data.units.items()))
    if setup.baseline_run_id:
        earlier = one(conn.execute(RUN_LIST + " WHERE r.id = %s AND r.tenant_id = %s", (setup.baseline_run_id, principal.tenant_id)).fetchone(), "earlier run")
        lines += _line("Compare with", f"the run of {earlier['dataset_name']} started {earlier['created_at']:%d %b %Y}")
    lines += _line("Time limit", f"{setup.budget.max_seconds // 60} minutes")
    return Card(title="Start this analysis?", lines=lines, warnings=warnings, confirm="Start the analysis")


def _start(conn: Any, principal: Principal, setup: RunSetup, proposal_id: str) -> Row:
    run = start_run(conn, principal.tenant_id, principal.user_id, setup.model_copy(update={"request_key": UUID(proposal_id)}))
    return {"kind": "run", "id": run["id"], "label": "Open the run"}


# --- training chosen models -------------------------------------------------------------------

def _training_card(conn: Any, principal: Principal, wanted: TrainingRequest) -> Card:
    version = dataset_version(conn, principal.tenant_id, wanted.dataset_version_id)
    if version["status"] != "ready":
        raise LunaError(ErrorCode.CONFLICT, "This dataset is not ready.")
    idea, goal = chosen_goal(conn, principal.tenant_id, wanted)
    policy = tenant_policy(conn, principal.tenant_id)
    if not policy.allow_training:
        raise LunaError(ErrorCode.POLICY_DENIED, "Your organization's rules do not allow training models.")
    chosen = list(dict.fromkeys(wanted.algorithms))
    lines = _line("Data", f"{version['dataset_name']}, version {version['number']}") + _line("Goal", idea.title)
    lines += _line("Models", ", ".join(CATALOG[a].name for a in chosen))
    lines += _line("Looks for", goal.positive_label)
    if goal.task is TaskType.BINARY and wanted.worse_mistake != "same":
        lines += _line("Worse mistake", f"{'Missing a real one' if wanted.worse_mistake == 'missed' else 'A false alarm'}. It counts {WORSE:.0f} times as much")
    if goal.task is TaskType.FORECAST:
        lines += _line("Looks ahead", f"{goal.periods_ahead} {goal.period}{'s' if goal.periods_ahead != 1 else ''}")
    lines += _line("Learns from", ", ".join(goal.feature_columns)) + _line("Left out on request", ", ".join(wanted.leave_out))
    warnings = list(idea.concerns)[:9]
    if not policy.allow_model_export:
        warnings.append("Your organization's rules do not allow downloading models, so you will see how good they are but get no files.")
    return Card(title=f"Train {'these models' if len(chosen) > 1 else 'this model'}?", lines=lines, warnings=warnings, confirm=f"Train {len(chosen)} models" if len(chosen) > 1 else "Train the model")


def _train(conn: Any, principal: Principal, wanted: TrainingRequest, proposal_id: str) -> Row:
    run = start_training(conn, principal.tenant_id, principal.user_id, wanted.model_copy(update={"request_key": UUID(proposal_id)}))
    return {"kind": "run", "id": run["id"], "label": "Open the run"}


# --- pausing, resuming and stopping -----------------------------------------------------------

VERBS = {"pause": ("Pause this run?", "Pause the run", "The current stage finishes first. You can resume it later."),
         "resume": ("Resume this run?", "Resume the run", ""), "cancel": ("Stop this run?", "Stop the run", "A stopped run cannot be continued. Finished stages are kept.")}


def _command_card(conn: Any, principal: Principal, command: RunCommand) -> Card:
    run = one(conn.execute(RUN_LIST + " WHERE r.id = %s AND r.tenant_id = %s", (command.run_id, principal.tenant_id)).fetchone(), "run")
    if run["status"] in TERMINAL_RUN:
        raise LunaError(ErrorCode.CONFLICT, "This run has already ended.")
    title, confirm_label, warning = VERBS[command.action]
    return Card(title=title, lines=_line("Run of", f"{run['dataset_name']}, version {run['dataset_version']}") + _line("Started", f"{run['created_at']:%d %b %Y, %H:%M} UTC"),
                warnings=[warning] if warning else [], confirm=confirm_label)


def _command(conn: Any, principal: Principal, command: RunCommand, proposal_id: str) -> Row:
    command_run(conn, principal, command.run_id, proposal_id, command.action, expected_revision=command.expected_revision)
    return {"kind": "run", "id": command.run_id, "label": "Open the run"}


# --- saving a workflow ------------------------------------------------------------------------

def _workflow_card(_conn: Any, _principal: Principal, draft: WorkflowDraft) -> Card:
    lines = _line("Name", draft.name)
    for node in draft.graph.nodes:
        spec = REGISTRY[node.kind]
        defaults = spec.params_model().model_dump(mode="json")
        changed = {k: v for k, v in node.params.items() if v != defaults.get(k)}
        titles = {k: spec.params_model.model_fields[k].title or k for k in changed}
        lines += _line(spec.title, "; ".join(f"{titles[k]}: {v}" for k, v in changed.items()) or "usual settings")
    return Card(title="Save this workflow?", lines=lines, warnings=["It is saved as a draft. Nothing runs until you publish it and start a run with it."], confirm="Save the draft")


def _save(conn: Any, principal: Principal, draft: WorkflowDraft, _proposal_id: str) -> Row:
    return {"kind": "workflow", "id": create_draft(conn, principal, draft.name, draft.graph)["id"], "label": "Open the workflow"}


register(Kind("start_run", EDIT, RunSetup, _run_card, _start))
register(Kind("train_models", EDIT, TrainingRequest, _training_card, _train))
register(Kind("run_command", EDIT, RunCommand, _command_card, _command))
register(Kind("save_workflow", EDIT, WorkflowDraft, _workflow_card, _save))
