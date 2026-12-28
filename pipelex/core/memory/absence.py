from __future__ import annotations

from typing import Any, Self, cast

from mthds.protocol.absence import ABSENCE_KEY, AbsenceKind
from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer, model_validator

from pipelex.errors.problem import PipelexProblem

__all__ = ["AbsenceKind", "AbsenceRecord"]


class AbsenceRecord(BaseModel):
    """A recorded fact that a named slot holds no value, with provenance (D2).

    Absence stays what it mechanically is — no Stuff under the name — but becomes a recorded
    fact: who produced it, why, and which upstream absence it chains to. Provenance is captured
    at the moment absence is produced, not reconstructed at failure time.

    The kinds and the members are those of the standard's absence document (`mthds.protocol.absence`), which `as_document`
    writes. A record of the kind `failed` is a failure that an output declared `??` tolerated: it carries the failure's
    problem in the caller's view, without a status, and its reason is that problem's detail. Being written wherever a run's
    result is, a record never holds what only an operator may read.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    variable_name: str
    kind: AbsenceKind = Field(strict=False)
    reason: str
    producing_pipe: str | None = None
    problem: PipelexProblem | None = None
    upstream: AbsenceRecord | None = None

    @model_validator(mode="before")
    @classmethod
    def read_document(cls, data: Any) -> Any:
        """Read a written absence document, whose `_absent` marks it and is no fact of the record."""
        if not isinstance(data, dict):
            return data
        members = cast("dict[str, Any]", data)
        if members.get(ABSENCE_KEY) is not True:
            return members
        return {name: value for name, value in members.items() if name != ABSENCE_KEY}

    @model_validator(mode="after")
    def check_members_of_the_kind(self) -> Self:
        """Hold the record to the standard's rules, so that it can always be written as an absence document.

        `problem` is there exactly when the kind is `failed`, and written for the caller, and `upstream` exactly when it is `skipped`.
        """
        for name, is_present, is_expected in (
            ("problem", self.problem is not None, self.kind.carries_problem),
            ("upstream", self.upstream is not None, self.kind.carries_upstream),
        ):
            if is_present != is_expected:
                msg = f"An absence of the kind '{self.kind}' {'needs' if is_expected else 'has no'} '{name}'"
                raise ValueError(msg)
        if self.problem is not None and (self.problem.status is not None or self.problem.diagnostics is not None):
            msg = "The problem of an absence is in the caller's view and has no status"
            raise ValueError(msg)
        return self

    @model_serializer(mode="wrap")
    def serialize_without_absent_members(self, handler: SerializerFunctionWrapHandler):
        """A member with no value is left out, never written as `null`. The return is deliberately unannotated: an annotation
        here would replace the model's published schema.
        """
        dumped: dict[str, Any] = handler(self)
        return {name: value for name, value in dumped.items() if value is not None}

    def as_document(self) -> dict[str, Any]:
        """The standard's absence document, in JSON types: this record's members after `_absent`, which marks the document alone."""
        return {ABSENCE_KEY: True, **self.model_dump(mode="json")}

    @property
    def is_skipped(self) -> bool:
        """Whether the value is absent because one it needs was."""
        return self.kind.carries_upstream

    def provenance_chain(self) -> list[AbsenceRecord]:
        """This record followed by its upstream chain, ending at the origin absence."""
        chain: list[AbsenceRecord] = []
        node: AbsenceRecord | None = self
        while node is not None:
            chain.append(node)
            node = node.upstream
        return chain

    def origin(self) -> AbsenceRecord:
        """The first absence in the chain — where absence entered the flow."""
        return self.provenance_chain()[-1]
