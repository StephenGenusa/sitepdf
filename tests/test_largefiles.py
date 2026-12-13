"""The local server that hands large files to the browser, asked over real HTTP."""
import urllib.error
import urllib.request

import pytest

from sitepdf.largefiles import LargeFiles, answer


class Route:
    """Stands in for Playwright's route; only records what it was answered with."""
    def fulfill(self, **kwargs):
        self.fulfilled = kwargs


@pytest.fixture
def large():
    files = LargeFiles(limit=5)
    yield files
    files.close()


def test_a_small_body_is_not_offered(large):
    assert large.offer(b"12345", {"content-type": "text/css"}) is None


def test_a_large_body_is_served_with_its_type_until_cleared(large):
    address = large.offer(b"0123456789", {"Content-Type": "image/gif"})
    assert large.is_ours(address) and not large.is_ours("https://e.com/a.gif")
    with urllib.request.urlopen(address) as resp:
        assert resp.read() == b"0123456789"
        assert resp.headers["Content-Type"] == "image/gif"
        assert resp.headers["Access-Control-Allow-Origin"] == "*"
    large.clear()
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(address)
    assert err.value.code == 404


def test_answer_redirects_a_large_body_and_fulfills_a_small_one(large):
    route = Route()
    answer(route, large, status=200, headers={"content-type": "image/gif"}, body=b"0123456789")
    assert route.fulfilled["status"] == 302
    assert large.is_ours(route.fulfilled["headers"]["location"])
    assert route.fulfilled["headers"]["access-control-allow-origin"] == "*"
    route = Route()
    answer(route, large, status=200, headers={}, body=b"123")
    assert route.fulfilled == {"status": 200, "headers": {}, "body": b"123"}
    route = Route()
    answer(route, None, status=200, headers={}, body=b"0123456789")
    assert route.fulfilled["body"] == b"0123456789"
