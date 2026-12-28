"""Resilience utilities: circuit breaker, retry, timeout."""

import asyncio
import logging
import time
from functools import wraps
from typing import Any, Callable, TypeVar, Optional, Set
from dataclasses import dataclass, field
from contextlib import asynccontextmanager

logger = logging.getLogger(__name__)

T = TypeVar('T')


@dataclass
class CircuitBreakerState:
    failures: int = 0
    last_failure_time: float = 0
    state: str = "closed"  # closed, open, half_open
    success_count: int = 0


class CircuitBreaker:
    """Circuit breaker for external service calls."""

    def __init__(
        self,
        name: str,
        failure_threshold: int = 5,
        recovery_timeout: float = 30.0,
        half_open_max_calls: int = 3,
        excluded_exceptions: Optional[Set[type]] = None,
    ):
        self.name = name
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.half_open_max_calls = half_open_max_calls
        self.excluded_exceptions = excluded_exceptions or {asyncio.CancelledError}
        self._state = CircuitBreakerState()
        self._lock = asyncio.Lock()

    @property
    def is_open(self) -> bool:
        if self._state.state == "open":
            if time.time() - self._state.last_failure_time >= self.recovery_timeout:
                return False  # Will transition to half_open on next call
            return True
        return False

    async def call(self, func: Callable[..., T], *args, **kwargs) -> T:
        async with self._lock:
            if self.is_open:
                raise CircuitBreakerOpenError(f"Circuit breaker '{self.name}' is OPEN")

            if self._state.state == "half_open" and self._state.success_count >= self.half_open_max_calls:
                self._state.state = "closed"
                self._state.failures = 0
                self._state.success_count = 0
                logger.info(f"Circuit breaker '{self.name}' CLOSED after successful recovery")

        try:
            result = await func(*args, **kwargs)
            async with self._lock:
                if self._state.state == "half_open":
                    self._state.success_count += 1
                else:
                    self._state.failures = 0
            return result
        except Exception as e:
            if type(e) in self.excluded_exceptions:
                raise
            async with self._lock:
                self._state.failures += 1
                self._state.last_failure_time = time.time()
                if self._state.failures >= self.failure_threshold:
                    self._state.state = "open"
                    logger.warning(f"Circuit breaker '{self.name}' OPENED after {self._state.failures} failures")
            raise

    def reset(self):
        """Manually reset the circuit breaker."""
        self._state = CircuitBreakerState()


class CircuitBreakerOpenError(Exception):
    """Raised when circuit breaker is open."""
    pass


# Global circuit breaker registry
_circuit_breakers: dict[str, CircuitBreaker] = {}


def get_circuit_breaker(name: str, **kwargs) -> CircuitBreaker:
    """Get or create a circuit breaker."""
    if name not in _circuit_breakers:
        _circuit_breakers[name] = CircuitBreaker(name, **kwargs)
    return _circuit_breakers[name]


async def retry_with_backoff(
    func: Callable[..., T],
    *args,
    max_retries: int = 3,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    exponential_base: float = 2.0,
    jitter: bool = True,
    retryable_exceptions: tuple = (Exception,),
    **kwargs,
) -> T:
    """Retry an async function with exponential backoff and jitter."""
    last_exception = None

    for attempt in range(max_retries + 1):
        try:
            return await func(*args, **kwargs)
        except retryable_exceptions as e:
            last_exception = e
            if attempt == max_retries:
                logger.error(
                    f"Function {func.__name__} failed after {max_retries + 1} attempts: {e}"
                )
                raise
            delay = min(base_delay * (exponential_base ** attempt), max_delay)
            if jitter:
                import random
                delay *= (0.5 + random.random())  # 0.5 to 1.5 multiplier
            logger.warning(
                f"Attempt {attempt + 1}/{max_retries + 1} failed for {func.__name__}: {e}. "
                f"Retrying in {delay:.2f}s..."
            )
            await asyncio.sleep(delay)

    raise last_exception


@asynccontextmanager
async def timeout_context(seconds: float):
    """Context manager for timeout with graceful cancellation."""
    try:
        yield
    except asyncio.TimeoutError:
        logger.warning(f"Operation timed out after {seconds}s")
        raise
    except asyncio.CancelledError:
        logger.debug("Operation cancelled")
        raise


def with_timeout(seconds: float):
    """Decorator to add timeout to an async function."""
    def decorator(func: Callable[..., T]) -> Callable[..., T]:
        @wraps(func)
        async def wrapper(*args, **kwargs) -> T:
            try:
                return await asyncio.wait_for(func(*args, **kwargs), timeout=seconds)
            except asyncio.TimeoutError:
                logger.error(f"{func.__name__} timed out after {seconds}s")
                raise
        return wrapper
    return decorator


class GracefulDegradation:
    """Feature flags and fallback responses for graceful degradation."""

    def __init__(self):
        self._features: dict[str, bool] = {}
        self._fallbacks: dict[str, Callable] = {}

    def enable(self, feature: str):
        self._features[feature] = True

    def disable(self, feature: str):
        self._features[feature] = False

    def is_enabled(self, feature: str) -> bool:
        return self._features.get(feature, True)  # Default enabled

    def register_fallback(self, feature: str, fallback: Callable):
        self._fallbacks[feature] = fallback

    async def execute_with_fallback(self, feature: str, func: Callable[..., T], *args, **kwargs) -> T:
        """Execute function with fallback if feature is disabled or fails."""
        if not self.is_enabled(feature):
            if feature in self._fallbacks:
                logger.info(f"Feature '{feature}' disabled, using fallback")
                return await self._fallbacks[feature](*args, **kwargs)
            raise FeatureDisabledError(f"Feature '{feature}' is disabled")

        try:
            return await func(*args, **kwargs)
        except Exception as e:
            logger.error(f"Feature '{feature}' failed: {e}")
            if feature in self._fallbacks:
                logger.info(f"Feature '{feature}' failed, using fallback")
                return await self._fallbacks[feature](*args, **kwargs)
            raise


class FeatureDisabledError(Exception):
    """Raised when a feature is disabled."""
    pass


# Global graceful degradation instance
degradation = GracefulDegradation()