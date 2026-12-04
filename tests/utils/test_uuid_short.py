from doggies.utils.uuid_short import generate_short_id


class TestGenerateShortId:
    def test_returns_10_chars(self):
        assert len(generate_short_id()) == 10

    def test_base62_chars_only(self):
        allowed = set("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
        for _ in range(100):
            assert set(generate_short_id()).issubset(allowed)

    def test_unique(self):
        ids = {generate_short_id() for _ in range(1000)}
        assert len(ids) == 1000
