"""Which constraints on fetched files each branch of a batch carries in its job.

A batch holds the files of its whole list to the formats of its slots and of the enclosing pipes' slots, and a host
runtime may run each branch as an execution of its own, handed the constraints in its job's metadata
(`pipelex.system.fetched_file_constraints`). A branch that carried the constraints on every item's file would make a
batch's jobs grow with the square of its width, so a branch leaves out those on the files of the other items.

It leaves out nothing else. A constraint on a file that no item of the list holds stays in every branch, whether or not
the branch's memory holds that file: a step of the branch may come by its address later, composed from parts or read from
a text kept in storage, and the enclosing pipe's slot holds it to its formats then too. A constraint on a file that the
branch's own item holds, or that a value every branch reads holds, stays as well.

Which files a value holds is read from its structure, as the constraints themselves are made
(`pipelex.pipe_machinery.received_file_formats`), never by looking for addresses in a text.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Self

from pipelex.core.stuffs.file_content import iter_every_file_content
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.pipe_machinery.received_file_formats import is_http_file
from pipelex.system.entry_file_reads import entry_file_url_digest
from pipelex.system.fetched_file_constraints import FetchedFileConstraints


class BranchFileConstraints:
    """The constraints each branch of one batch carries, worked out once for the batch.

    The values are walked once, when the batch starts, so what a branch then costs is what it carries, not the number of
    constraints in force.

    Args:
        constraints: The constraints in force for the batch, the outermost pipe's first.
        shared_positions: The positions of the constraints every branch carries, in order.
        positions_by_item: For each item, the positions of the constraints on the files it holds that not every branch
            carries, in order.
    """

    def __init__(self, *, constraints: FetchedFileConstraints, shared_positions: Sequence[int], positions_by_item: Sequence[Sequence[int]]) -> None:
        self._constraints = constraints
        self._shared_positions = shared_positions
        self._positions_by_item = positions_by_item

    @classmethod
    def make(cls, *, constraints: FetchedFileConstraints, items: Sequence[StuffContent], shared_contents: Iterable[StuffContent]) -> Self:
        """Work out what each branch carries.

        Args:
            constraints: The constraints in force for the batch, the outermost pipe's first.
            items: The items of the batched list, one per branch. None is walked when no constraint is in force.
            shared_contents: The values of the batch's memory that every branch is given a copy of.
        """
        if not constraints:
            return cls(constraints=constraints, shared_positions=(), positions_by_item=[() for _ in items])
        digests_by_item = [_http_file_digests(content=item) for item in items]
        items_only_digests = {digest for item_digests in digests_by_item for digest in item_digests}
        for shared_content in shared_contents:
            items_only_digests -= _http_file_digests(content=shared_content)

        shared_positions: list[int] = []
        positions_by_digest: defaultdict[str, list[int]] = defaultdict(list)
        for position, constraint in enumerate(constraints):
            if constraint.url_digest in items_only_digests:
                positions_by_digest[constraint.url_digest].append(position)
            else:
                shared_positions.append(position)
        return cls(
            constraints=constraints,
            shared_positions=shared_positions,
            positions_by_item=[
                sorted(position for digest in item_digests if digest in positions_by_digest for position in positions_by_digest[digest])
                for item_digests in digests_by_item
            ],
        )

    def for_branch(self, *, branch_index: int) -> FetchedFileConstraints:
        """The constraints branch `branch_index` carries, in the order they are in force, the outermost pipe's first."""
        own_positions = self._positions_by_item[branch_index]
        return tuple(self._constraints[position] for position in sorted((*self._shared_positions, *own_positions)))


def _http_file_digests(*, content: StuffContent) -> set[str]:
    """The digests of the http(s) files a value holds at any depth, the ones a constraint can name."""
    return {
        entry_file_url_digest(url=file_content.url)
        for _, file_content in iter_every_file_content(value=content, path=())
        if is_http_file(content=file_content)
    }
