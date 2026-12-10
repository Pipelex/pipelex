"""A content as an instance of a native content class, the shape every content takes when it crosses into a leaf.

A concept that refines a native concept, such as `[concept.DamagePhoto] refines = "Image"`, gets a content class the
concept factory generates per run: a subclass of the native one (`ImageContent`), named `<domain>__<Concept>` and
registered only in the run's own class registry. kajson encodes an instance under that generated name, so a process
that never loaded the method's bundle, such as a host runtime's worker decoding a leaf's assignment, cannot decode it.
A leaf boundary model therefore carries every content typed as a native class as an instance of exactly that class
(`native_content_of`), whatever concept the value had in the run.

A refining concept declares no fields of its own: `refines` and `structure` are mutually exclusive in a concept's
blueprint, and the class the factory generates for a refinement adds nothing to its base. So the native class's fields
are all the content holds, and rebuilding it as that class loses nothing a leaf could read.
"""

from typing import TypeVar

from pipelex.core.stuffs.stuff_content import StuffContent

NativeContentT = TypeVar("NativeContentT", bound=StuffContent)


def native_content_of(*, content: NativeContentT, native_class: type[NativeContentT]) -> NativeContentT:
    """The content as an instance of exactly `native_class`, built from that class's declared fields.

    A content already of exactly that class is returned unchanged. Any other, which is an instance of a subclass, such as
    the class a concept refining the native one generated, is rebuilt from the values of the native class's fields, so it
    encodes under the native class's name. Private attributes, which no dump carries, are not rebuilt.

    Args:
        content: A content of `native_class` or of one of its subclasses.
        native_class: The native content class the content is to be an instance of.

    Raises:
        TypeError: The content is not an instance of `native_class`.
    """
    if type(content) is native_class:
        return content
    if not isinstance(content, native_class):
        msg = f"A content of class '{type(content).__name__}' cannot be carried as a '{native_class.__name__}', which it does not subclass."
        raise TypeError(msg)
    return native_class.model_validate({field_name: getattr(content, field_name) for field_name in native_class.model_fields})
