from enum import StrEnum


class Jinja2FilterName(StrEnum):
    FORMAT = "format"
    TAG = "tag"
    ESCAPE_SCRIPT_TAG = "escape_script_tag"
    WITH_IMAGES = "with_images"
    MARKDOWN = "markdown"


class Jinja2ContextKey(StrEnum):
    TAG_STYLE = "tag_style"
    TEXT_FORMAT = "text_format"
    IMAGE_REGISTRY = "image_registry"
    # Starts with an underscore, which no input name may, so it never shadows an input
    DOCUMENT_TOKENS = "_document_tokens"
    PRINT_GUARD = "_print_guard"
