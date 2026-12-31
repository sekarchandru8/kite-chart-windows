# Types of the Rust core, for the type checker: Python can't see inside the
# compiled module, so this says what each Rust function takes and returns.
# tools/lint.py points mypy here. Keep it in step with the #[pyfunction] /
# #[pymethods] in src/*.rs (tools/lint.py also checks every name below exists).
from typing import Any, Mapping, final

__version__: str
__all__ = ["CandleSeries", "CandleStore", "Market", "SymbolIndex", "__version__", "brokerage_report",
           "build_instruments", "candles_series_obj", "fno_underlyings", "instruments_from_csv",
           "kite_candles", "lev_filter", "mem_report", "parse_ticks"]

# Every class is @final (a Rust class can't be subclassed) and is built
# through __new__, which is where PyO3 puts the arguments.

# ---- kitelists.rs: the market sweep behind the four lists --------------------
@final
class Market:
    def __new__(cls, bodies: list[bytes] = ...) -> Market:
        """Raw /quote replies -> one sweep. ValueError on a reply it can't read."""
    @property
    def session(self) -> str: ...               # "YYYY-MM-DD" of the latest session
    def movers(self, min_price: float | None = None, max_price: float | None = None,
               min_volume: float = 0.0, limit: int = 4,
               skip: set[str] = ...) -> dict[str, list[dict[str, Any]]]: ...  # {"up", "down"}
    def most_active(self, min_price: float | None = None, max_price: float | None = None,
                    top: int = 20, limit: int = 4,
                    skip: set[str] = ...) -> dict[str, list[dict[str, Any]]]: ...       # {"up", "down"}
    def breadth(self) -> dict[str, int]: ...    # total / advances / declines / unchanged

def fno_underlyings(body: bytes) -> list[str]: ...

# ---- leverage.rs ---------------------------------------------------------------
def lev_filter(rows: list[dict[str, Any]], levs: Mapping[str, float | None], nse: Mapping[str, Any],
               limit: int = 4) -> list[dict[str, Any]]: ...

# ---- instruments.rs: instrument map + symbol search ----------------------------
@final
class SymbolIndex:
    def __new__(cls, entries: list[tuple[str, str]] = ...) -> SymbolIndex: ...
    def search(self, query: str, limit: int = 12) -> list[dict[str, str]]: ...   # [{"symbol", "name"}]
    def name_of(self, symbol: str) -> str: ...
    def matching(self, name_words: list[str], symbol_ends: list[str]) -> list[str]: ...

def build_instruments(rows: list[dict[str, Any]]) -> tuple[dict[str, int], SymbolIndex]: ...
def instruments_from_csv(body: bytes) -> tuple[dict[str, int], SymbolIndex]: ...

# ---- candles.rs ------------------------------------------------------------------
@final
class CandleSeries:
    @property
    def json(self) -> str: ...                  # [{"time", "open", "high", "low", "close", "volume"}, ...]
    @property
    def last_close(self) -> float | None: ...

def candles_series_obj(raw: list[dict[str, Any]], rule: str | None = None) -> CandleSeries: ...
def kite_candles(body: bytes, rule: str | None = None) -> CandleSeries: ...

@final
class CandleStore:
    def __new__(cls) -> CandleStore: ...
    def get(self, key: str, since: int | None, now: float, max_age: float) -> tuple[CandleSeries, float] | None: ...
    def put(self, key: str, series: CandleSeries, from_: int, full: bool, now: float, sent: float) -> None: ...

# ---- ticks.rs / procmem.rs / brokerage.rs ---------------------------------------
def parse_ticks(bin: bytes) -> list[dict[str, Any]] | None: ...   # None: kiteconnect must decode it
def mem_report(self_pid: int) -> dict[str, Any]: ...
def brokerage_report(trades: list[dict[str, Any]]) -> dict[str, Any]: ...
