import pytest

from pipelex.tools.misc.hash_utils import hash_md5_to_int


class TestHashMd5ToInt:
    @pytest.mark.parametrize(
        ("input_string", "expected"),
        [
            # Known MD5 hashes converted to int
            ("hello", 0x5D41402ABC4B2A76B9719D911017C592),
            ("", 0xD41D8CD98F00B204E9800998ECF8427E),
            ("test", 0x098F6BCD4621D373CADE4E832627B4F6),
        ],
    )
    def test_hash_md5_to_int(self, input_string: str, expected: int) -> None:
        """Test MD5 hashing produces expected integer values."""
        assert hash_md5_to_int(input_string) == expected
