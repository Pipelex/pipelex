from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, has_work_policy

# What opens each entry of a zip archive's directory.
_DIRECTORY_ENTRY_SIGNATURE = b"PK\x01\x02"


def ask_for_archive_entries(*, data: bytes) -> None:
    """Ask the work policy whether a zip archive's directory may be read, which makes an object of each entry it lists.

    The entries are counted by the signature that opens each, over the whole file, so the count holds whatever the archive
    states of itself. It is never below the entries read, and is above them only when a file kept in the archive holds the
    signature too, as an Office file kept uncompressed in another does.

    Raises:
        WorkRefusedError: The work policy refuses an archive of that many entries.
    """
    if has_work_policy():
        check_work(place=WorkPlace.ARCHIVE_ENTRIES, amounts={WorkMeasure.ITEMS: data.count(_DIRECTORY_ENTRY_SIGNATURE)})
