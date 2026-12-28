from pipelex.tools.misc.byte_budget_cache import ByteBudgetCache


class TestByteBudgetCache:
    def test_the_least_recently_used_entry_is_released_first(self) -> None:
        cache: ByteBudgetCache[str, str] = ByteBudgetCache(budget_bytes=100, entry_bytes=50)
        cache.keep(key="a", value="first", weight=50)
        cache.keep(key="b", value="second", weight=50)
        assert cache.get(key="a") == "first"
        cache.keep(key="c", value="third", weight=10)
        assert cache.get(key="b") is None
        assert cache.get(key="a") == "first"
        assert cache.get(key="c") == "third"
        assert cache.held_bytes == 60

    def test_the_number_of_entries_is_bounded_too(self) -> None:
        cache: ByteBudgetCache[int, int] = ByteBudgetCache(budget_bytes=100, entry_bytes=50, max_entries=2)
        for index in range(3):
            cache.keep(key=index, value=index, weight=1)
        assert len(cache) == 2
        assert cache.get(key=0) is None

    def test_an_entry_past_its_own_bound_is_not_kept(self) -> None:
        cache: ByteBudgetCache[str, str] = ByteBudgetCache(budget_bytes=100, entry_bytes=50)
        cache.keep(key="a", value="kept", weight=50)
        cache.keep(key="b", value="too heavy", weight=51)
        assert cache.get(key="b") is None
        assert cache.get(key="a") == "kept"

    def test_an_entry_kept_again_replaces_its_weight(self) -> None:
        cache: ByteBudgetCache[str, str] = ByteBudgetCache(budget_bytes=100, entry_bytes=50)
        cache.keep(key="a", value="first", weight=40)
        cache.keep(key="a", value="second", weight=10)
        assert cache.get(key="a") == "second"
        assert cache.held_bytes == 10
        cache.clear()
        assert len(cache) == 0
        assert cache.held_bytes == 0
