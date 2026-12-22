"""Связь Guard, очереди и бюджета Groq для существующего AnalysisRunService."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.domain.contracts import AnalysisV1
from app.domain.inference import JsonResult
from app.domain.planner import IdeaV1
from app.frozen.search import FrozenSearch
from app.integrations.groq import GroqProviderFactory
from app.services.evidence_pack import EvidencePack
from app.services.frozen_context import FrozenCacheAccess, FrozenContext
from app.services.guard import (
    Consent,
    Context,
    Guard,
    GuardBudget,
    GuardDenied,
    References,
    Scope,
    ToolRequest,
)
from app.services.guard_consent import NOTICE_VERSION, granted
from app.services.memory_cache import ScopedStageCache, conversation_write_guard
from app.services.retrieval import CandidateRetrievalService
from app.storage.jobs import JobRepository
from app.storage.models import AnalysisRun, RunEvidence


@dataclass(frozen=True)
class FrozenAnalysisProfile:
    engine: FrozenSearch
    groq: GroqProviderFactory
    profile: Literal["hybrid", "hybrid_graph"]
    allow_hybrid: bool = False
    max_requests: int = 6
    max_tokens: int = 300000
    max_cost: Decimal = Decimal("0.20")
    prompt_token_limit: int = 32768
    forbidden_values: tuple[str, ...] = ()


class GuardedRun:
    """Порты Guard привязаны к одному run, lease и ревизии согласия."""

    def __init__(
        self, sessions: sessionmaker[Session], profile: FrozenAnalysisProfile, *,
        run_id: UUID, owner_id: UUID, conversation_id: UUID, worker: str, token: int,
        deadline: float, cancel: asyncio.Event, count: Callable[[str], int],
        load_evidence: Callable[[Session, AnalysisRun], tuple[IdeaV1, EvidencePack]],
        retrieval_config_hash: str,
        runtime_identity: dict[str, Any],
        stage_cache: ScopedStageCache | None = None,
    ) -> None:
        self.sessions, self.profile = sessions, profile
        self.run_id, self.owner_id, self.conversation_id = run_id, owner_id, conversation_id
        self.worker, self.token = worker, token
        self.count, self.load_evidence = count, load_evidence
        self.stage_cache = stage_cache
        self.provider = profile.groq.for_run(
            max_requests=profile.max_requests,
            max_tokens=profile.max_tokens,
            max_cost=profile.max_cost,
        )
        identity = {
            "profile": profile.profile, "allow_hybrid": profile.allow_hybrid,
            "retrieval_config_hash": retrieval_config_hash,
            "groq_profile_digest": profile.groq.profile_digest,
            "max_requests": profile.max_requests, "max_tokens": profile.max_tokens,
            "max_cost": str(profile.max_cost), "prompt_token_limit": profile.prompt_token_limit,
            "runtime": runtime_identity, "max_calls": 5,
        }
        self.identity = identity
        with sessions() as db, db.begin():
            run = self._run(db)
            consent = granted(db, run.id)
            if consent is None:
                raise GuardDenied("GUARD_SCOPE_OR_CONSENT")
            self.revision = consent.revision
            db_now = db.scalar(select(func.statement_timestamp()))
            if db_now is None:
                raise GuardDenied("GUARD_PORT_FAILURE")
            now = db_now.timestamp()
            state = run.config_versions_json.get("guarded_run_v1")
            if state is None:
                state = {
                    "identity": identity, "consent_revision": str(self.revision),
                    "deadline_at": now + deadline - time.monotonic(),
                    "calls": 0, **self.provider.budget.reservation_state(),
                }
                run.config_versions_json = {**run.config_versions_json, "guarded_run_v1": state}
            if state["identity"] != identity or state["consent_revision"] != str(self.revision):
                raise GuardDenied("GUARD_SCOPE_OR_CONSENT")
            self.provider.budget.restore_reservation_state(state)
            deadline = min(deadline, time.monotonic() + state["deadline_at"] - now)
        self.budget = GuardBudget(5, deadline, cancel, calls=state["calls"])
        self.guard = Guard(
            authority=self, provider=None, tools=self, notice_version=NOTICE_VERSION,
            forbidden_values=profile.forbidden_values,
        )
        self.budget.check()

    def _run(self, db: Session) -> AnalysisRun:
        run = JobRepository(db).fenced_run(self.run_id, worker=self.worker, token=self.token)
        if (
            run is None or run.owner_user_id != self.owner_id
            or run.conversation_id != self.conversation_id
        ):
            raise GuardDenied("GUARD_FENCE_LOST")
        return run

    def _consent(self, db: Session, scope: Scope) -> Consent:
        run = self._run(db)
        row = granted(db, run.id)
        expected = Scope(
            self.owner_id, self.conversation_id, run.id, run.index_generation_id or run.id,
        )
        if (
            scope != expected
            or row is None or row.revision != self.revision
        ):
            raise GuardDenied("GUARD_SCOPE_OR_CONSENT")
        return Consent(scope, row.notice_version, True, row.revision)

    def scope(self) -> Scope:
        self.budget.check()
        with self.sessions() as db, db.begin():
            run = self._run(db)
            scope = Scope(
                self.owner_id, self.conversation_id, run.id, run.index_generation_id or run.id,
            )
            self._consent(db, scope)
            return scope

    async def check(self, principal: UUID, selected: Scope) -> Consent | None:
        if principal != self.owner_id:
            return None
        with self.sessions() as db, db.begin():
            return self._consent(db, selected)

    async def context(self, selected: Scope) -> Context:
        raise GuardDenied("GUARD_PORT_MISSING")

    async def references(self, selected: Scope) -> References:
        with self.sessions() as db, db.begin():
            self._consent(db, selected)
            ids = db.scalars(select(RunEvidence.evidence_id).where(
                RunEvidence.run_id == selected.run_id
            ))
            return References(frozenset(), frozenset(ids))

    async def evidence(self, selected: Scope) -> tuple[IdeaV1, EvidencePack]:
        with self.sessions() as db, db.begin():
            self._consent(db, selected)
            return self.load_evidence(db, self._run(db))

    async def dispatch(
        self, *, scope: Scope, name: str, arguments: dict[str, Any],
        timeout: float, cancel: asyncio.Event,
    ) -> FrozenContext:
        if name != "search" or arguments["limit"] != 20:
            raise GuardDenied("GUARD_TOOL_ARGS")
        self._checkpoint(scope)
        access = None
        if self.stage_cache is not None:
            with self.sessions() as db, db.begin():
                self._consent(db, scope)
                version = self._run(db).idea_version_id

            def authorize() -> None:
                self.budget.check()
                with self.sessions() as db, db.begin():
                    self._consent(db, scope)
                    if self._run(db).idea_version_id != version:
                        raise GuardDenied("GUARD_SCOPE_OR_CONSENT")

            access = FrozenCacheAccess(
                idea_version=str(version),
                runtime_identity=self.identity,
                authorize=authorize,
                write_guard=lambda: conversation_write_guard(
                    self.sessions, self.owner_id, self.conversation_id,
                    missing_error=lambda: GuardDenied("GUARD_FENCE_LOST"),
                ),
            )
        return await CandidateRetrievalService.search_frozen(
            self.profile.engine, question=arguments["query"], language=self.language,
            profile=self.profile.profile, generation_id=scope.snapshot_id,
            owner_id=scope.owner_id, conversation_id=scope.conversation_id,
            allow_hybrid=self.profile.allow_hybrid,
            cache=self.stage_cache, cache_access=access,
        )

    async def search(self, question: str, language: str, generation: UUID) -> FrozenContext:
        scope = self.scope()
        if scope.snapshot_id != generation:
            raise GuardDenied("GUARD_SCOPE_OR_CONSENT")
        self.language = language
        result = await self.guard.dispatch(
            principal=self.owner_id, scope=scope, budget=self.budget,
            request=ToolRequest("search", {"query": question, "limit": 20}),
        )
        if not isinstance(result, FrozenContext):
            raise GuardDenied("GUARD_PORT_FAILURE")
        return result

    def _checkpoint(self, scope: Scope) -> None:
        # Резерв сохраняется до операции, даже если исход HTTP неизвестен.
        self.budget.check()
        with self.sessions() as db, db.begin():
            self._consent(db, scope)
            run = self._run(db)
            state = run.config_versions_json["guarded_run_v1"]
            run.config_versions_json = {
                **run.config_versions_json,
                "guarded_run_v1": {
                    **state, "calls": self.budget.calls, **self.provider.budget.reservation_state(),
                },
            }

    async def complete_json(
        self, *, system: str, data: dict[str, Any], model_id: str,
        prompt_version: str, request_id: str, timeout: float,
        schema: dict[str, Any], max_output_tokens: int,
    ) -> JsonResult:
        scope = self.scope()

        async def invoke(
            instructions: str, serialized: str, authorize: Callable[[], Awaitable[None]],
        ) -> JsonResult:
            self._checkpoint(scope)

            async def before_request() -> None:
                await authorize()
                self._checkpoint(scope)

            try:
                return await self.provider.complete_guarded_json(
                    system=instructions, data=serialized, model_id=model_id,
                    prompt_version=prompt_version, request_id=request_id, schema=schema,
                    timeout=min(timeout, self.budget.check()), max_output_tokens=max_output_tokens,
                    cancel=self.budget.cancel, before_request=before_request,
                )
            finally:
                # Сохранить запрет новых запросов при превышении резерва по usage.
                self._checkpoint(scope)

        return await self.guard.complete_json(
            principal=self.owner_id, scope=scope, budget=self.budget,
            system=system, data=data, schema=schema, count=self.count,
            token_limit=self.profile.prompt_token_limit, output_tokens=max_output_tokens,
            invoke=invoke,
        )

    async def validate(self, analysis: AnalysisV1 | None) -> None:
        scope = self.scope()
        if analysis is not None:
            await self.guard.validate_analysis_evidence(
                principal=self.owner_id, scope=scope, analysis=analysis, budget=self.budget,
            )
