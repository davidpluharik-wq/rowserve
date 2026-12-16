"""Tests for the fixed-window rate limiter."""

from __future__ import annotations

import unittest
from concurrent.futures import ThreadPoolExecutor

from rowserve.errors import InputError
from rowserve.ratelimit import RateDecision, RateLimiter, validate_rate
from tests.support import FixedClock


class RateValidationTests(unittest.TestCase):
    def test_valid_rates(self):
        self.assertEqual(validate_rate(0, 60), (0, 60))
        self.assertEqual(validate_rate(120, 60), (120, 60))
        self.assertEqual(validate_rate(1, 1), (1, 1))

    def test_invalid_rates(self):
        cases = [
            ((-1, 60), "rate limit must be a non-negative integer"),
            (("5", 60), "rate limit must be a non-negative integer"),
            ((True, 60), "rate limit must be a non-negative integer"),
            ((5, 0), "rate window must be a positive integer"),
            ((5, -1), "rate window must be a positive integer"),
            ((5, "60"), "rate window must be a positive integer"),
            ((5, False), "rate window must be a positive integer"),
            ((0, 0), "rate window must be a positive integer"),
        ]
        for args, message in cases:
            with self.subTest(args=args):
                with self.assertRaises(InputError) as caught:
                    validate_rate(*args)
                self.assertEqual(str(caught.exception), message)

    def test_limiter_constructor_validates(self):
        with self.assertRaises(InputError):
            RateLimiter(-1, 60)
        with self.assertRaises(InputError):
            RateLimiter(1, 0)


class RateLimiterTests(unittest.TestCase):
    def test_disabled_limiter_allows_everything(self):
        limiter = RateLimiter(0, 60, clock=FixedClock(120.0))
        for _ in range(10):
            self.assertEqual(limiter.check("client"), RateDecision(True, 0, 0))

    def test_allows_then_denies_with_retry_after(self):
        clock = FixedClock(120.0)
        limiter = RateLimiter(3, 60, clock=clock)
        self.assertEqual(limiter.check("a"), RateDecision(True, 0, 2))
        self.assertEqual(limiter.check("a"), RateDecision(True, 0, 1))
        self.assertEqual(limiter.check("a"), RateDecision(True, 0, 0))
        self.assertEqual(limiter.check("a"), RateDecision(False, 60, 0))

    def test_retry_after_rounds_up(self):
        clock = FixedClock(125.5)
        limiter = RateLimiter(1, 60, clock=clock)
        self.assertTrue(limiter.check("a").allowed)
        decision = limiter.check("a")
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.retry_after, 55)
        self.assertEqual(decision.remaining, 0)

    def test_retry_after_never_zero(self):
        clock = FixedClock(179.999)
        limiter = RateLimiter(1, 60, clock=clock)
        self.assertTrue(limiter.check("a").allowed)
        self.assertEqual(limiter.check("a").retry_after, 1)

    def test_window_reset_after_boundary(self):
        clock = FixedClock(120.0)
        limiter = RateLimiter(2, 60, clock=clock)
        self.assertTrue(limiter.check("a").allowed)
        self.assertTrue(limiter.check("a").allowed)
        self.assertFalse(limiter.check("a").allowed)
        clock.set(180.0)
        self.assertEqual(limiter.check("a"), RateDecision(True, 0, 1))
        clock.set(239.9)
        self.assertTrue(limiter.check("a").allowed)
        self.assertFalse(limiter.check("a").allowed)

    def test_clients_are_independent(self):
        limiter = RateLimiter(1, 60, clock=FixedClock(120.0))
        self.assertTrue(limiter.check("a").allowed)
        self.assertFalse(limiter.check("a").allowed)
        self.assertEqual(limiter.check("b"), RateDecision(True, 0, 0))

    def test_stale_clients_are_dropped(self):
        clock = FixedClock(120.0)
        limiter = RateLimiter(1, 60, clock=clock)
        limiter.check("a")
        limiter.check("b")
        self.assertEqual(sorted(limiter._windows), ["a", "b"])
        clock.set(180.0)
        limiter.check("c")
        self.assertEqual(sorted(limiter._windows), ["c"])

    def test_explicit_now_overrides_clock(self):
        limiter = RateLimiter(1, 60, clock=FixedClock(0.0))
        self.assertTrue(limiter.check("a", now=600.0).allowed)
        self.assertFalse(limiter.check("a", now=600.0).allowed)
        self.assertTrue(limiter.check("a", now=660.0).allowed)

    def test_concurrent_checks_respect_limit(self):
        limiter = RateLimiter(5, 60, clock=FixedClock(120.0))

        def call(index):
            return limiter.check("shared").allowed

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(call, range(40)))
        self.assertEqual(results.count(True), 5)
        self.assertEqual(results.count(False), 35)


if __name__ == "__main__":
    unittest.main()
