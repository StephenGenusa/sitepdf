from sitepdf.headers import as_dict, pairs, request_pairs, response_pairs


class Resp:
    def __init__(self, array=None, headers=None):
        if array is not None:
            self.headers_array = array
        self.headers = headers or {}


def test_pairs_accepts_the_three_shapes():
    want = [["A", "1"], ["b", "2"]]
    assert pairs({"A": "1", "b": "2"}) == want
    assert pairs([{"name": "A", "value": "1"}, {"name": "b", "value": "2"}]) == want
    assert pairs([("A", "1"), ("b", "2")]) == want


def test_response_pairs_keep_duplicates_and_order_and_drop_set_cookie():
    resp = Resp(array=[{"name": "Link", "value": "<a>"},
                       {"name": "Set-Cookie", "value": "s=1"},
                       {"name": "Link", "value": "<b>"}])
    assert response_pairs(resp) == [["Link", "<a>"], ["Link", "<b>"]]


def test_response_pairs_fall_back_to_the_dict():
    assert response_pairs(Resp(headers={"etag": "x"})) == [["etag", "x"]]


def test_only_private_headers_gives_an_empty_list():
    assert response_pairs(Resp(headers={"SET-COOKIE": "s=1"})) == []


def test_request_pairs_drop_credentials_and_the_custom_user_agent():
    sent = {"Cookie": "c", "authorization": "a", "Proxy-Authorization": "p",
            "user-agent": "Bot/1 (me@example.org)", "accept": "*/*"}
    assert request_pairs(sent) == [["user-agent", "Bot/1 (me@example.org)"],
                                   ["accept", "*/*"]]
    assert request_pairs(sent, keep_user_agent=False) == [["accept", "*/*"]]


def test_as_dict_joins_repeats():
    assert as_dict([["Link", "<a>"], ["link", "<b>"], ["ETag", "x"]]) == {
        "link": "<a>, <b>", "etag": "x"}


def test_as_dict_keeps_one_copy_of_a_value_sent_twice():
    # Playwright's own dict does the same; "*, *" is not a valid allow-origin value
    sent = [["Access-Control-Allow-Origin", "*"], ["Vary", "Origin"],
            ["access-control-allow-origin", "*"], ["Vary", "Origin"], ["Vary", "Accept"]]
    assert as_dict(sent) == {"access-control-allow-origin": "*", "vary": "Origin, Accept"}
