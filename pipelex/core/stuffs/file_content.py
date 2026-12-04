"""The content classes of the file-valued natives, `Image`, `Document` and `Audio`, stated once.

Every walk that visits a run's files, such as the input normalizer and the naming of produced files, reads this
tuple: a class missing from it would be skipped silently, so a new file native is added here and nowhere else.
"""

from typing import Final

from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent

FileContent = ImageContent | DocumentContent | AudioContent

FILE_CONTENT_CLASSES: Final = (ImageContent, DocumentContent, AudioContent)
