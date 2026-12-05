"""Server-rendered localhost development administration for routing rules."""

from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session, sessionmaker

from ..auth.actors import request_actor
from ..request_security import csrf_protect
from ..routing_admin import (
    RoutingAdminError,
    RoutingRuleInput,
    condition_values,
    create_rule,
    list_destination_queues,
    list_rules,
    set_rule_enabled,
    update_rule,
)
from ..web import get_session_factory, templates

router = APIRouter()
_CONDITION_FIELDS = ("language", "language_form", "script", "category", "urgency")


@router.get("/admin/routing-rules", name="routing-rules")
def routing_rules(
    request: Request,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
) -> Response:
    return _render(request, session_factory)


@router.post("/admin/routing-rules")
def create_routing_rule(
    request: Request,
    name: Annotated[str, Form()],
    priority: Annotated[str, Form()],
    queue_id: Annotated[str, Form()],
    conditions: Annotated[str, Form()] = "{}",
    enabled: Annotated[str, Form()] = "on",
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    try:
        create_rule(
            session_factory,
            _input(name, priority, queue_id, conditions, enabled),
            actor=request_actor(request, allow_development=True),
        )
    except RoutingAdminError as exc:
        return _render(
            request,
            session_factory,
            error=str(exc),
            form=_form_values(name, priority, queue_id, conditions, enabled),
            status_code=422,
        )
    return RedirectResponse("/admin/routing-rules", status_code=303)


@router.get("/admin/routing-rules/{rule_id}/edit")
def edit_routing_rule(
    request: Request,
    rule_id: int,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
) -> Response:
    rules = list_rules(session_factory)
    rule = next((candidate for candidate in rules if candidate.id == rule_id), None)
    if rule is None:
        raise HTTPException(status_code=404, detail="routing rule not found")
    return _render(request, session_factory, edit_rule=rule)


@router.post("/admin/routing-rules/{rule_id}")
def update_routing_rule(
    request: Request,
    rule_id: int,
    name: Annotated[str, Form()],
    priority: Annotated[str, Form()],
    queue_id: Annotated[str, Form()],
    conditions: Annotated[str, Form()] = "{}",
    enabled: Annotated[str, Form()] = "on",
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    try:
        update_rule(
            session_factory,
            rule_id,
            _input(name, priority, queue_id, conditions, enabled),
            actor=request_actor(request, allow_development=True),
        )
    except RoutingAdminError as exc:
        return _render(
            request,
            session_factory,
            error=str(exc),
            form=_form_values(name, priority, queue_id, conditions, enabled),
            edit_rule=next(
                (rule for rule in list_rules(session_factory) if rule.id == rule_id),
                None,
            ),
            status_code=422,
        )
    return RedirectResponse("/admin/routing-rules", status_code=303)


@router.post("/admin/routing-rules/{rule_id}/enabled")
def toggle_routing_rule(
    request: Request,
    rule_id: int,
    enabled: Annotated[str, Form()],
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> RedirectResponse:
    try:
        set_rule_enabled(
            session_factory,
            rule_id,
            enabled.lower() in {"1", "true", "on", "yes"},
            actor=request_actor(request, allow_development=True),
        )
    except RoutingAdminError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return RedirectResponse("/admin/routing-rules", status_code=303)


def _render(
    request: Request,
    factory: sessionmaker[Session],
    *,
    error: str | None = None,
    form: dict[str, str] | None = None,
    edit_rule: object | None = None,
    status_code: int = 200,
) -> Response:
    return templates.TemplateResponse(
        request=request,
        name="routing_rules.html",
        context={
            "rules": list_rules(factory),
            "queues": list_destination_queues(factory),
            "condition_values": condition_values(),
            "condition_fields": _CONDITION_FIELDS,
            "error": error,
            "form": form or {},
            "edit_rule": edit_rule,
        },
        status_code=status_code,
    )


def _input(
    name: str, priority: str, queue_id: str, conditions: str, enabled: str
) -> RoutingRuleInput:
    try:
        parsed_conditions = json.loads(conditions)
    except json.JSONDecodeError as exc:
        raise RoutingAdminError("conditions must be a JSON object") from exc
    try:
        parsed_priority = int(priority)
        parsed_queue_id = int(queue_id)
    except (TypeError, ValueError) as exc:
        raise RoutingAdminError("priority and destination queue are numeric") from exc
    return RoutingRuleInput(
        name=name,
        priority=parsed_priority,
        queue_id=parsed_queue_id,
        conditions=parsed_conditions,
        enabled=enabled.lower() in {"1", "true", "on", "yes"},
    )


def _form_values(
    name: str, priority: str, queue_id: str, conditions: str, enabled: str
) -> dict[str, str]:
    return {
        "name": name,
        "priority": priority,
        "queue_id": queue_id,
        "conditions": conditions,
        "enabled": enabled,
    }
