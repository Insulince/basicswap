# -*- coding: utf-8 -*-

# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.

"""The AMM settles a lost submission reply by itself instead of pausing forever."""

import importlib.util
import os
import unittest

_SCRIPT_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "scripts", "createoffers.py"
)
_spec = importlib.util.spec_from_file_location("createoffers", _SCRIPT_PATH)
createoffers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(createoffers)

resolve = createoffers.resolve_pending_action
GRACE = createoffers.PENDING_GRACE_SECONDS

T0 = 1_796_972_851
COINS = {
    "BTCB2": {"name": "Bitcoin Blake2b"},
    "BTC": {"name": "Bitcoin"},
}
CONFIG = {
    "offers": [{"id": "offer_sell", "coin_from": "BTCB2", "coin_to": "BTC"}],
    "bids": [{"id": "bid_buy"}],
}


def offer_row(oid, created, coin_from="Bitcoin Blake2b", coin_to="Bitcoin"):
    return {
        "offer_id": oid,
        "created_at": created,
        "coin_from": coin_from,
        "coin_to": coin_to,
    }


class FakeApi:
    def __init__(self, sentoffers=(), sentbids=(), fail=False):
        self.rows = {"sentoffers": list(sentoffers), "sentbids": list(sentbids)}
        self.fail = fail
        self.calls = []

    def __call__(self, endpoint, data):
        self.calls.append((endpoint, dict(data)))
        if self.fail:
            return {"error": "Request timed out"}
        rows = sorted(self.rows[endpoint], key=lambda r: -r["created_at"])
        if endpoint == "sentbids":
            rows = [r for r in rows if r["offer_id"] == data["offer_id"]]
        return rows[data["offset"] : data["offset"] + data["limit"]]


def offer_intent():
    return {
        "template": "offer_sell",
        "endpoint": "offers/new",
        "offer_id": None,
        "time": T0,
    }


class ResolvePendingOfferTest(unittest.TestCase):
    def test_waits_while_the_post_could_still_land(self):
        state = {"pending_action": offer_intent(), "offers": {}}
        api = FakeApi(sentoffers=[offer_row("old", T0 - 300)])
        self.assertIsNone(resolve(api, CONFIG, state, T0 + 60, COINS))
        self.assertIn("pending_action", state)

    def test_clears_after_grace_when_nothing_was_created(self):
        state = {
            "pending_action": offer_intent(),
            "offers": {"offer_sell": [{"offer_id": "old"}]},
        }
        api = FakeApi(sentoffers=[offer_row("old", T0 - 300)])
        msg = resolve(api, CONFIG, state, T0 + GRACE, COINS)
        self.assertIn("created nothing", msg)
        self.assertIn("AMM process", msg)  # always copied into basicswap.log
        self.assertNotIn("pending_action", state)
        self.assertEqual(state["offers"], {"offer_sell": [{"offer_id": "old"}]})

    def test_adopts_the_offer_the_lost_reply_created(self):
        state = {
            "pending_action": offer_intent(),
            "offers": {"offer_sell": [{"offer_id": "old"}]},
        }
        api = FakeApi(sentoffers=[offer_row("old", T0 - 300), offer_row("new", T0 + 3)])
        msg = resolve(
            api, CONFIG, state, T0 + 30, COINS
        )  # no need to wait out the grace
        self.assertIn("new", msg)
        self.assertNotIn("pending_action", state)
        self.assertEqual(
            state["offers"]["offer_sell"][-1], {"offer_id": "new", "time": T0 + 3}
        )

    def test_ignores_tracked_and_other_pair_offers(self):
        state = {
            "pending_action": offer_intent(),
            "offers": {"offer_sell": [{"offer_id": "mine"}]},
        }
        api = FakeApi(
            sentoffers=[
                offer_row("mine", T0 + 1),  # already recorded
                offer_row(
                    "manual", T0 + 2, "Bitcoin", "Bitcoin Blake2b"
                ),  # other direction
            ]
        )
        self.assertIsNone(resolve(api, CONFIG, state, T0 + 30, COINS))
        msg = resolve(api, CONFIG, state, T0 + GRACE, COINS)
        self.assertIn("created nothing", msg)
        self.assertEqual(state["offers"], {"offer_sell": [{"offer_id": "mine"}]})

    def test_keeps_waiting_while_basicswap_cannot_answer(self):
        state = {"pending_action": offer_intent(), "offers": {}}
        with self.assertRaises(ValueError):
            resolve(FakeApi(fail=True), CONFIG, state, T0 + 10 * GRACE, COINS)
        self.assertIn("pending_action", state)

    def test_pages_until_rows_predate_the_post(self):
        newer = [
            offer_row(f"x{i}", T0 + 10 + i, "Bitcoin", "Monero") for i in range(30)
        ]
        state = {"pending_action": offer_intent(), "offers": {}}
        api = FakeApi(
            sentoffers=newer + [offer_row("hit", T0 + 2), offer_row("old", T0 - 999)]
        )
        msg = resolve(api, CONFIG, state, T0 + 60, COINS)
        self.assertIn("hit", msg)
        self.assertEqual([c[1]["offset"] for c in api.calls], [0, 25])

    def test_deleted_template_clears_without_adopting(self):
        state = {
            "pending_action": dict(offer_intent(), template="offer_gone"),
            "offers": {},
        }
        api = FakeApi(sentoffers=[offer_row("stray", T0 + 2)])
        msg = resolve(api, CONFIG, state, T0 + GRACE, COINS)
        self.assertIn("created nothing", msg)
        self.assertEqual(state["offers"], {})


class ResolvePendingBidTest(unittest.TestCase):
    def bid_row(self, bid_id, created, offer_id="target"):
        return {"bid_id": bid_id, "offer_id": offer_id, "created_at": created}

    def test_adopts_bid_for_bid_template(self):
        state = {
            "pending_action": {
                "template": "bid_buy",
                "endpoint": "bids/new",
                "offer_id": "target",
                "time": T0,
            },
            "bids": {"bid_buy": []},
        }
        api = FakeApi(
            sentbids=[
                self.bid_row("b1", T0 + 4),
                self.bid_row("other", T0 + 4, "elsewhere"),
            ]
        )
        msg = resolve(api, CONFIG, state, T0 + 20, COINS)
        self.assertIn("b1", msg)
        self.assertEqual(
            state["bids"]["bid_buy"], [{"bid_id": "b1", "time": T0 + 4, "active": True}]
        )
        self.assertEqual(api.calls[0][1]["offer_id"], "target")

    def test_adopts_prebid_for_offer_template(self):
        state = {
            "pending_action": {
                "template": "offer_sell",
                "endpoint": "bids/new",
                "offer_id": "target",
                "time": T0,
            }
        }
        msg = resolve(
            FakeApi(sentbids=[self.bid_row("p1", T0 + 1)]),
            CONFIG,
            state,
            T0 + 20,
            COINS,
        )
        self.assertIn("p1", msg)
        self.assertEqual(state["prebids"]["offer_sell"], [{"bid_id": "p1"}])

    def test_clears_bid_after_grace(self):
        state = {
            "pending_action": {
                "template": "bid_buy",
                "endpoint": "bids/new",
                "offer_id": "target",
                "time": T0,
            },
            "bids": {"bid_buy": [{"bid_id": "b0"}]},
        }
        api = FakeApi(sentbids=[self.bid_row("b0", T0 + 1)])  # already tracked
        self.assertIsNone(resolve(api, CONFIG, state, T0 + 20, COINS))
        self.assertIn("created nothing", resolve(api, CONFIG, state, T0 + GRACE, COINS))
        self.assertNotIn("pending_action", state)


if __name__ == "__main__":
    unittest.main()
