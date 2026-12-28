import time

from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work


class ExtractedImagesTally:
    """The images one extraction has kept so far, which the work policy is asked about before each one more."""

    def __init__(self, *, nb_expected_images: int = 0):
        """Start the tally of an extraction, with how many images it is to keep in all when that is known beforehand."""
        self._nb_expected_images = nb_expected_images
        self._nb_images = 0
        self._nb_bytes = 0
        self._started_at = time.monotonic()

    def ask_for_image(self, *, nb_bytes: int = 0) -> None:
        """Ask whether one more image, of `nb_bytes` bytes when they are known, may be kept.

        Raises:
            WorkRefusedError: The work policy refuses it.
        """
        check_work(
            place=WorkPlace.EXTRACTED_IMAGES,
            amounts={
                WorkMeasure.ITEMS: max(self._nb_images + 1, self._nb_expected_images),
                WorkMeasure.BYTES: self._nb_bytes + nb_bytes,
                WorkMeasure.SECONDS: int(time.monotonic() - self._started_at),
            },
        )

    def count_bytes(self, *, nb_bytes: int) -> None:
        self._nb_bytes += nb_bytes

    def count_image(self) -> None:
        self._nb_images += 1
