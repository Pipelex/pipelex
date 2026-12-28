import time
from collections.abc import Generator
from contextlib import contextmanager

from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work


class ExtractedImagesTally:
    """The images one extraction has kept so far, which the work policy is asked about before each one more."""

    def __init__(self, *, nb_expected_images: int = 0):
        """Start the tally of an extraction, with how many images it is to keep in all when that is known beforehand."""
        self._nb_expected_images = nb_expected_images
        self._nb_images = 0
        self._nb_bytes = 0
        self._started_at = time.monotonic()
        # The time of the turns ended, for an extraction that works in turns.
        self._seconds_of_turns = 0.0

    @contextmanager
    def turn(self) -> Generator[None, None, None]:
        """Count the time of the block, for an extraction that waits between its turns: the time outside them is not counted."""
        self._started_at = time.monotonic()
        try:
            yield
        finally:
            self._seconds_of_turns += time.monotonic() - self._started_at

    def ask_for_image(self, *, nb_bytes: int = 0) -> None:
        """Ask whether one more image, of `nb_bytes` bytes when they are known, may be kept.

        Raises:
            WorkRefusedError: The work policy refuses it.
        """
        self._ask(nb_images=self._nb_images + 1, nb_bytes=self._nb_bytes + nb_bytes)

    def ask_to_look_further(self) -> None:
        """Ask whether the extraction may go on looking for images, stating those it kept and the time it took so far.

        Raises:
            WorkRefusedError: The work policy refuses it.
        """
        self._ask(nb_images=self._nb_images, nb_bytes=self._nb_bytes)

    def _ask(self, *, nb_images: int, nb_bytes: int) -> None:
        check_work(
            place=WorkPlace.EXTRACTED_IMAGES,
            amounts={
                WorkMeasure.ITEMS: max(nb_images, self._nb_expected_images),
                WorkMeasure.BYTES: nb_bytes,
                WorkMeasure.SECONDS: int(self._seconds_of_turns + time.monotonic() - self._started_at),
            },
        )

    def count_bytes(self, *, nb_bytes: int) -> None:
        self._nb_bytes += nb_bytes

    def count_image(self) -> None:
        self._nb_images += 1
