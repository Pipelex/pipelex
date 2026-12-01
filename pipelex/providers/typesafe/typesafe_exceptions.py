from typing import ClassVar

from mthds.protocol.problem.registry import CoreCode

from pipelex.cogt.exceptions import CogtError
from pipelex.errors.error_code_declaration import ErrorCodeDeclaration, ErrorCodeSet
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode


class TypesafeError(CogtError):
    """Base for every error this backend raises, so callers can catch the provider as a family.

    Raised itself for a backend with no API key, which is the deployment's missing credential.
    """

    error_code: ClassVar[ErrorCodeDeclaration] = PipelexErrorCode.CONFIG_CREDENTIAL_MISSING


class TypesafeJudgmentResponseError(TypesafeError):
    """The TypeSafe API answered a judgment with an answer that is missing, or of the wrong kind.

    The worker asks a named question of a known kind and reads the answer back under the same
    name; an answer that is absent, or that came back as a choice where a rating was asked for,
    cannot be translated at all. The family's own guard in ``JudgmentWorkerAbstract`` catches the
    same two mistakes one layer up, but only after translation has already had to produce
    something — so this is where the wrong shape actually stops.
    """

    error_code = CoreCode.PROVIDER_RESPONSE_INVALID


class TypesafeQuestionUnsupportedError(TypesafeError):
    """The question is legal MTHDS that this backend will not serve.

    The vendor's own bounds, not the language's: a rating scale longer than this backend answers.
    Enforcing it here rather than in the blueprint is deliberate — a method that exceeds it stays
    valid and a different judgment backend may well accept it. The scale is written in the method, so it is
    ``model.capability_unsupported``; a rating level with neither a label nor a description, which the blueprint
    already refuses, is ``runtime.unexpected``, which its raise site chooses.
    """

    error_code = ErrorCodeSet(default=CoreCode.MODEL_CAPABILITY_UNSUPPORTED, others=(CoreCode.RUNTIME_UNEXPECTED,))


class TypesafeImageUnsupportedError(TypesafeError):
    """A judgment image this backend will not send: a format, a size or a weight past what TypeSafe Jev reads.

    Jev reads still PNG and JPEG images between fixed pixel and byte limits, and the API refuses anything else
    with a bare ``400`` or ``413`` that names no image. The image is the caller's file and changes from run to
    run, so each refusal is an input error, raised before any request with the limit it broke: a format it does
    not read is ``input.file_type_unsupported``, a file that does not decode ``input.file_unreadable``, an image
    whose sides lie outside the pixels it reads ``pipelex.input.image_dimensions_unsupported``, one past the bytes
    Jev reads per image ``input.too_large``, and images that each fit but together, with the text and the questions,
    pass the bytes of one request ``pipelex.input.prompt_too_large``, which blames no single input. The raise site
    chooses.
    """

    error_code = ErrorCodeSet(
        default=CoreCode.INPUT_TOO_LARGE,
        others=(
            CoreCode.INPUT_FILE_TYPE_UNSUPPORTED,
            CoreCode.INPUT_FILE_UNREADABLE,
            PipelexErrorCode.INPUT_IMAGE_DIMENSIONS_UNSUPPORTED,
            PipelexErrorCode.INPUT_PROMPT_TOO_LARGE,
        ),
    )
