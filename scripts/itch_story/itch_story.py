#!/usr/bin/env python3
"""Tell the story of a Nasdaq TotalView-ITCH 5.0 capture, one message at a time.

Walks a length-prefixed .bin capture made by scripts/decompress.py and writes one log
line per message to logs/<capture>.story.log (git-ignored). Only the message types
written down in scripts/itch_story/README.md are decoded. The first message of any other type
stops the walk with an error naming the spec section to learn next. The log is
written either way.

    scripts/itch_story/itch_story.py                     # data/functional/functional.bin
    scripts/itch_story/itch_story.py data/stress/stress.bin
"""

from __future__ import annotations

import argparse
import mmap
import sys
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CAPTURE = REPO_ROOT / "data" / "functional" / "functional.bin"
DEFAULT_LOG_DIR = REPO_ROOT / "logs"
SPEC = "docs/NQTVITCHSpecification.pdf"

FRAME_LENGTH_SIZE = 2  # every message is preceded by its length (big-endian)
HEADER_SIZE = 11  # Message Type, Stock Locate, Tracking Number, Timestamp

# Where each message type is described in the spec. Only used to point at what to learn next.
SPEC_SECTIONS = {
    "S": "1.1 System Event Message",
    "R": "1.2.1 Stock Directory",
    "H": "1.2.2 Stock Trading Action",
    "Y": "1.2.3 Reg SHO Short Sale Price Test Restricted Indicator",
    "L": "1.2.4 Market Participant Position",
    "V": "1.2.5 MWCB Decline Level",
    "W": "1.2.5 MWCB Status",
    "K": "1.2.6 Quoting Period Update",
    "J": "1.2.7 LULD Auction Collar",
    "h": "1.2.8 Operational Halt",
    "A": "1.3.1 Add Order - No MPID Attribution",
    "F": "1.3.2 Add Order with MPID Attribution",
    "E": "1.4.1 Order Executed",
    "C": "1.4.2 Order Executed With Price",
    "X": "1.4.3 Order Cancel",
    "D": "1.4.4 Order Delete",
    "U": "1.4.5 Order Replace",
    "P": "1.5.1 Trade Message (Non-Cross)",
    "Q": "1.5.2 Cross Trade",
    "B": "1.5.3 Broken Trade / Order Execution",
    "I": "1.6 Net Order Imbalance Indicator (NOII)",
    "N": "1.7 Retail Price Improvement Indicator (RPII)",
    "O": "1.8 Direct Listing with Capital Raise Price Discovery",
}

# System Event codes in the order they arrive during a day: (name, story).
SYSTEM_EVENTS = {
    "O": (
        "Start of Messages",
        "The feed opens. This is the first message of the trading day.",
    ),
    "S": (
        "Start of System hours",
        "Nasdaq is open and starts accepting orders.",
    ),
    "Q": (
        "Start of Market hours",
        "Regular market hours begin: market-hours orders can now execute.",
    ),
    "M": (
        "End of Market hours",
        "Regular market hours end: market-hours orders can no longer execute.",
    ),
    "E": (
        "End of System hours",
        (
            "Nasdaq is closed and accepts no new orders today. Broken Trade and Order "
            "Delete messages can still arrive."
        ),
    ),
    "C": (
        "End of Messages",
        "The feed closes. This is the last message of the trading day.",
    ),
}
DAILY_ORDER = list(SYSTEM_EVENTS)

# Stock Directory code tables (spec 1.2.1 and Appendices D and E). " " is how the feed says "not available".
MARKET_CATEGORIES = {
    "Q": "Nasdaq Global Select Market",
    "G": "Nasdaq Global Market",
    "S": "Nasdaq Capital Market",
    "N": "New York Stock Exchange (NYSE)",
    "A": "NYSE American",
    "P": "NYSE Arca",
    "Z": "Cboe BZX (BATS Z)",
    "V": "Investors' Exchange (IEX)",
    "M": "an exchange the spec doesn't list (seen only on the test issue MTEST)",
    " ": "no listing market given",
}
NASDAQ_LISTED = {"Q", "G", "S"}
FINANCIAL_STATUSES = {
    "N": "Normal",
    "D": "Deficient",
    "E": "Delinquent",
    "Q": "Bankrupt",
    "S": "Suspended",
    "G": "Deficient and Bankrupt",
    "H": "Deficient and Delinquent",
    "J": "Delinquent and Bankrupt",
    "K": "Deficient, Delinquent and Bankrupt",
    "C": "Creations and/or Redemptions Suspended (ETP)",
    " ": "not available (not Nasdaq-listed)",
}
ISSUE_CLASSIFICATIONS = {
    "A": "American Depositary Share",
    "B": "Bond",
    "C": "Common Stock",
    "F": "Depository Receipt",
    "I": "144A",
    "L": "Limited Partnership",
    "N": "Notes",
    "O": "Ordinary Share",
    "P": "Preferred Stock",
    "Q": "Other Securities",
    "R": "Right",
    "S": "Shares of Beneficial Interest",
    "T": "Convertible Debenture",
    "U": "Unit",
    "V": "Units/Beneficial Interest",
    "W": "Warrant",
}
ISSUE_SUB_TYPES = {
    "A": "Preferred Trust Securities",
    "AI": "Alpha Index ETNs",
    "B": "Index Based Derivative",
    "C": "Common Shares",
    "CB": "Commodity Based Trust Shares",
    "CF": "Commodity Futures Trust Shares",
    "CL": "Commodity-Linked Securities",
    "CM": "Commodity Index Trust Shares",
    "CO": "Collateralized Mortgage Obligation",
    "CT": "Currency Trust Shares",
    "CU": "Commodity-Currency-Linked Securities",
    "CW": "Currency Warrants",
    "D": "Global Depositary Shares",
    "E": "ETF-Portfolio Depositary Receipt",
    "EG": "Equity Gold Shares",
    "EI": "ETN-Equity Index-Linked Securities",
    "EM": "NextShares Exchange Traded Managed Fund",
    "EN": "Exchange Traded Notes",
    "EU": "Equity Units",
    "F": "HOLDRS",
    "FI": "ETN-Fixed Income-Linked Securities",
    "FL": "ETN-Futures-Linked Securities",
    "G": "Global Shares",
    "I": "ETF-Index Fund Shares",
    "IR": "Interest Rate",
    "IW": "Index Warrant",
    "IX": "Index-Linked Exchangeable Notes",
    "J": "Corporate Backed Trust Security",
    "L": "Contingent Litigation Right",
    "LL": "Limited Liability Company (LLC)",
    "M": "Equity-Based Derivative",
    "MF": "Managed Fund Shares",
    "ML": "ETN-Multi-Factor Index-Linked Securities",
    "MT": "Managed Trust Securities",
    "N": "NY Registry Shares",
    "O": "Open Ended Mutual Fund",
    "P": "Privately Held Security",
    "PP": "Poison Pill",
    "PU": "Partnership Units",
    "Q": "Closed-End Funds",
    "R": "Reg-S",
    "RC": "Commodity-Redeemable Commodity-Linked Securities",
    "RF": "ETN-Redeemable Futures-Linked Securities",
    "RT": "REIT",
    "RU": "Commodity-Redeemable Currency-Linked Securities",
    "S": "SEED",
    "SC": "Spot Rate Closing",
    "SI": "Spot Rate Intraday",
    "T": "Tracking Stock",
    "TC": "Trust Certificates",
    "TU": "Trust Units",
    "U": "Portal",
    "V": "Contingent Value Right",
    "W": "Trust Issued Receipts",
    "WC": "World Currency Option",
    "X": "Trust",
    "Y": "Other",
    "Z": "Not Applicable",
}
YES_NO_NA = {"Y", "N", " "}
LULD_TIERS = {"1", "2", " "}

# Stock Trading Action states (spec 1.2.2): (name, story).
TRADING_STATES = {
    "H": (
        "Halted",
        "halted across all U.S. equity markets: nothing executes until it is released",
    ),
    "P": (
        "Paused",
        (
            "paused for at least 5 minutes across all U.S. equity markets by LULD (Limit Up-Limit Down). "
            "Orders can still be entered, but nothing executes until the reopening auction"
        ),
    ),
    "Q": (
        "Quotation only",
        (
            "released for quotation: orders can be entered and are displayed, but nothing executes until "
            "Nasdaq's halt cross, the auction that opens IPOs and reopens halted symbols"
        ),
    ),
    "T": ("Trading", "trading on Nasdaq"),
}
# Trading Action reason codes (spec Appendix C), stripped of their padding. "" is four spaces: "not available".
HALT_REASONS = {
    "T1": "Halt News Pending",
    "T2": "Halt News Disseminated",
    "T5": "Single Security Trading Pause In Effect",
    "T6": "Regulatory Halt - Extraordinary Market Activity",
    "T8": "Halt ETF",
    "T12": "Trading Halted; For Information Requested by Listing Market",
    "H4": "Halt Non-Compliance",
    "H9": "Halt Filings Not Current",
    "H10": "Halt SEC Trading Suspension",
    "H11": "Halt Regulatory Concern",
    "O1": "Operations Halt; Contact Market Operations",
    "LUDP": "Volatility Trading Pause",
    "LUDS": "Volatility Trading Pause - Straddle Condition",
    "MWC1": "Market Wide Circuit Breaker Halt - Level 1",
    "MWC2": "Market Wide Circuit Breaker Halt - Level 2",
    "MWC3": "Market Wide Circuit Breaker Halt - Level 3",
    "MWC0": "Market Wide Circuit Breaker Halt - Carry over from previous day",
    "IPO1": "IPO Issue Not Yet Trading",
    "M1": "Corporate Action",
    "M2": "Quotation Not Available",
}
RELEASE_REASONS = {
    "T3": "News and Resumption Times",
    "T7": "Single Security Trading Pause / Quotation Only Period",
    "R4": "Qualifications Issues Reviewed/Resolved; Quotations/Trading to Resume",
    "R9": "Filing Requirements Satisfied/Resolved; Quotations/Trading To Resume",
    "C3": "Issuer News Not Forthcoming; Quotations/Trading To Resume",
    "C4": "Qualifications Halt ended; Maintenance Requirements Met; Resume",
    "C9": "Qualifications Halt Concluded; Filings Met; Quotes/Trades To Resume",
    "C11": "Trade Halt Concluded By Other Regulatory Auth.; Quotes/Trades Resume",
    "MWCQ": "Market Wide Circuit Breaker Resumption",
    "R1": "New Issue Available",
    "R2": "Issue Available",
    "IPOQ": "IPO Security Released for Quotation (Nasdaq Securities Only)",
    "IPOE": "IPO Security - Positioning Window Extension (Nasdaq Securities Only)",
}
TRADING_ACTION_REASONS = {**HALT_REASONS, **RELEASE_REASONS, "": "Reason Not Available"}


class StoryError(Exception):
    """The capture contradicts what we have written down, or reaches something we haven't learnt yet."""


def read_be(buf: memoryview, offset: int, size: int) -> int:
    """Read an unsigned big-endian integer of `size` bytes.

    int.from_bytes(..., "big") reads the bytes in network order whatever the host's
    byte order (sys.byteorder) is, so no swap is needed. Single bytes and Alpha fields
    have no byte order, so they're never converted.
    """
    return int.from_bytes(buf[offset : offset + size], "big")


def read_alpha(buf: memoryview, offset: int, size: int) -> str:
    """Read an Alpha field: ASCII, left-justified and padded on the right with spaces."""
    return bytes(buf[offset : offset + size]).decode("ascii").rstrip(" ")


def read_code(buf: memoryview, offset: int) -> str:
    """Read a 1-byte Alpha code. Unlike read_alpha it keeps a space, because " " is a code ("not available")."""
    return chr(buf[offset])


def check_code(
    field: str, code: str, allowed: Collection[str], section: str = "1.2.1"
) -> str:
    if code not in allowed:
        raise StoryError(
            f"{field} code {code!r} isn't in the spec. Read {SPEC} section {section}."
        )
    return code


def format_timestamp(ns: int) -> str:
    seconds, nanos = divmod(ns, 1_000_000_000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{nanos:09d}"


def logfmt(**fields: object) -> str:
    """One `key=value` record per line, so the log reads as text and parses as data."""
    parts: list[str] = []
    for key, value in fields.items():
        text = str(value)
        if not text or any(c in text for c in ' "='):
            text = '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
        parts.append(f"{key}={text}")
    return " ".join(parts)


@dataclass(frozen=True, slots=True)
class Header:
    """The 11 bytes every ITCH 5.0 message starts with."""

    message_type: str  # offset 0, 1 byte
    stock_locate: (
        int  # offset 1, 2 bytes: index of the stock for today, 0 if not stock related
    )
    tracking_number: int  # offset 3, 2 bytes: Nasdaq internal tracking number
    timestamp_ns: int  # offset 5, 6 bytes: nanoseconds since midnight

    @classmethod
    def decode(cls, msg: memoryview) -> Header:
        return cls(
            message_type=chr(msg[0]),
            stock_locate=read_be(msg, 1, 2),
            tracking_number=read_be(msg, 3, 2),
            timestamp_ns=read_be(msg, 5, 6),
        )


@dataclass(frozen=True, slots=True)
class StockDirectory:
    """The reference data a Stock Directory (R) message gives one symbol for the day."""

    locate: int  # offset 1, 2 bytes: from the header
    symbol: str  # offset 11, 8 bytes
    market: str  # offset 19
    status: str  # offset 20: Financial Status Indicator
    round_lot: int  # offset 21, 4 bytes
    round_lots_only: str  # offset 25
    issue_class: str  # offset 26
    sub_type: str  # offset 27, 2 bytes
    authenticity: str  # offset 29
    sho_threshold: str  # offset 30
    ipo: str  # offset 31
    luld_tier: str  # offset 32
    etp: str  # offset 33
    leverage: int  # offset 34, 4 bytes: ETP Leverage Factor
    inverse: str  # offset 38

    @classmethod
    def decode(cls, locate: int, msg: memoryview) -> StockDirectory:
        """Read and check every field after the header, in message order."""
        symbol = read_alpha(msg, 11, 8)
        if not symbol:
            raise StoryError(f"locate {locate} has an empty symbol")
        entry = cls(
            locate=locate,
            symbol=symbol,
            market=check_code("Market Category", read_code(msg, 19), MARKET_CATEGORIES),
            status=check_code(
                "Financial Status Indicator", read_code(msg, 20), FINANCIAL_STATUSES
            ),
            round_lot=read_be(msg, 21, 4),
            round_lots_only=check_code(
                "Round Lots Only", read_code(msg, 25), {"Y", "N"}
            ),
            issue_class=check_code(
                "Issue Classification", read_code(msg, 26), ISSUE_CLASSIFICATIONS
            ),
            sub_type=check_code(
                "Issue Sub-Type", read_alpha(msg, 27, 2), ISSUE_SUB_TYPES
            ),
            authenticity=check_code("Authenticity", read_code(msg, 29), {"P", "T"}),
            sho_threshold=check_code(
                "Short Sale Threshold Indicator", read_code(msg, 30), YES_NO_NA
            ),
            ipo=check_code("IPO Flag", read_code(msg, 31), YES_NO_NA),
            luld_tier=check_code(
                "LULD Reference Price Tier", read_code(msg, 32), LULD_TIERS
            ),
            etp=check_code("ETP Flag", read_code(msg, 33), YES_NO_NA),
            leverage=read_be(msg, 34, 4),
            inverse=check_code("Inverse Indicator", read_code(msg, 38), {"Y", "N"}),
        )
        if entry.round_lot == 0:
            raise StoryError(f"{symbol} has a round lot of 0 shares")
        return entry

    def fields(self) -> dict[str, object]:
        """The log fields, in message order."""
        return {
            "symbol": self.symbol,
            "market": self.market,
            "status": self.status,
            "round_lot": self.round_lot,
            "round_lots_only": self.round_lots_only,
            "class": self.issue_class,
            "sub_type": self.sub_type,
            "authenticity": self.authenticity,
            "sho_threshold": self.sho_threshold,
            "ipo": self.ipo,
            "luld_tier": self.luld_tier,
            "etp": self.etp,
            "leverage": self.leverage,
            "inverse": self.inverse,
        }

    def story(self) -> str:
        story = [
            f"{self.symbol} is locate {self.locate} today, listed on {MARKET_CATEGORIES[self.market]}."
        ]
        if self.market in NASDAQ_LISTED:
            story.append(f"Nasdaq listing status: {FINANCIAL_STATUSES[self.status]}.")
        lots = (
            "only round lots are accepted"
            if self.round_lots_only == "Y"
            else "odd and mixed lots are accepted"
        )
        story.append(f"A round lot is {self.round_lot} shares; {lots}.")
        story.append(
            f"{ISSUE_CLASSIFICATIONS[self.issue_class]}, {ISSUE_SUB_TYPES[self.sub_type]}."
        )
        flag_notes = (
            (
                self.authenticity == "T",
                "Test issue: firms trade it to check their systems end to end. Keep it off public displays and out of market analytics.",
            ),
            (
                self.sho_threshold == "Y",
                "On the Reg SHO threshold list: short sales that fail to settle must be closed out.",
            ),
            (self.ipo == "Y", "Set up as a new IPO."),
        )
        story.extend(note for applies, note in flag_notes if applies)
        story.append(
            f"LULD Tier {self.luld_tier}."
            if self.luld_tier != " "
            else "No LULD tier given."
        )
        if self.etp == "Y":
            story.append(self.etp_note())
        return " ".join(story)

    def etp_note(self) -> str:
        factor = (
            f"leverage factor {self.leverage}"
            if self.leverage
            else "no leverage factor given"
        )
        return f"ETP, {factor}{', inverse' if self.inverse == 'Y' else ''}."


@dataclass(frozen=True, slots=True)
class StockTradingAction:
    """A Stock Trading Action (H) message: the trading state of one symbol from now on."""

    locate: int  # offset 1, 2 bytes: from the header
    symbol: str  # offset 11, 8 bytes
    state: str  # offset 19: Trading State
    reserved: str  # offset 20: always a space in our captures
    reason: str  # offset 21, 4 bytes: Appendix C code, "" when not available

    @classmethod
    def decode(cls, locate: int, msg: memoryview) -> StockTradingAction:
        return cls(
            locate=locate,
            symbol=read_alpha(msg, 11, 8),
            state=check_code(
                "Trading State", read_code(msg, 19), TRADING_STATES, "1.2.2"
            ),
            reserved=check_code("Reserved", read_code(msg, 20), {" "}, "1.2.2"),
            reason=check_code(
                "Trading Action Reason",
                read_alpha(msg, 21, 4),
                TRADING_ACTION_REASONS,
                "Appendix C",
            ),
        )

    def fields(self, was: str | None) -> dict[str, object]:
        return {
            "symbol": self.symbol,
            "state": self.state,
            "was": was or "none",
            "reason": self.reason or "none",
        }

    def story(self, entry: StockDirectory, was: str | None, in_spin: bool) -> str:
        story = [self.headline(was, in_spin)]
        if self.reason:
            story.append(
                f"Reason {self.reason}: {TRADING_ACTION_REASONS[self.reason]}."
            )
        if not in_spin and self.may_be_other_markets_pause(entry):
            story.append(
                f"Listed on {MARKET_CATEGORIES[entry.market]}: Nasdaq sends that market's LULD pauses as halts, so this may be one."
            )
        return " ".join(story)

    def headline(self, was: str | None, in_spin: bool) -> str:
        if in_spin:
            if self.state == "T":
                return f"{self.symbol} can trade from the start of System hours."
            return f"{self.symbol} starts the day {TRADING_STATES[self.state][1]}."
        if self.state == "T":
            return f"{self.symbol} {self.resumes(was)}"
        return f"{self.symbol} is {TRADING_STATES[self.state][1]}."

    def may_be_other_markets_pause(self, entry: StockDirectory) -> bool:
        """A halt with no reason on a symbol listed elsewhere may be that market's LULD pause."""
        unexplained_halt = self.state == "H" and not self.reason
        return unexplained_halt and entry.market not in NASDAQ_LISTED

    @staticmethod
    def resumes(was: str | None) -> str:
        if was == "P":
            return "reopens after its LULD pause and trades on Nasdaq again."
        if was == "Q":
            return "leaves its quotation-only period and trades on Nasdaq again."
        if was == "H":
            return "is released from its halt and trades on Nasdaq again."
        return "is trading on Nasdaq."


class Story:
    """Decodes the message types we know and remembers what the day has shown so far."""

    def __init__(self) -> None:
        self.last_system_event: str | None = None
        # Today's locate -> Stock Directory entry. Later messages only carry the locate.
        self.directory: dict[int, StockDirectory] = {}
        # Today's locate -> Trading State, from Stock Trading Action messages.
        self.trading_state: dict[int, str] = {}
        self.tellers: dict[
            str, tuple[int, Callable[[Header, memoryview], dict[str, object]]]
        ] = {
            "S": (12, self.system_event),
            "R": (39, self.stock_directory),
            "H": (25, self.stock_trading_action),
        }

    def tell(self, header: Header, msg: memoryview) -> dict[str, object]:
        if header.message_type not in self.tellers:
            section = SPEC_SECTIONS.get(header.message_type, "not in the spec")
            raise StoryError(
                f"message type {header.message_type!r} isn't mapped yet. Read {SPEC} section "
                + f"'{section}', explain it, then add it to scripts/itch_story/README.md and this script."
            )
        length, teller = self.tellers[header.message_type]
        if len(msg) != length:
            raise StoryError(
                f"a {header.message_type!r} message is {length} bytes, but this one is {len(msg)}"
            )
        return teller(header, msg)

    def system_event(self, header: Header, msg: memoryview) -> dict[str, object]:
        code = read_alpha(msg, 11, 1)
        self.check_system_event(header.stock_locate, code)
        self.last_system_event = code
        name, story = SYSTEM_EVENTS[code]
        if code == "S":
            story += self.end_of_spin()
        return {"event": code, "story": f"{name}. {story}"}

    def check_system_event(self, locate: int, code: str) -> None:
        """A System Event has locate 0, a known code and comes in the day's order."""
        if locate != 0:
            raise StoryError(f"a System Event's Stock Locate is always 0, got {locate}")
        if code not in SYSTEM_EVENTS:
            raise StoryError(
                f"unknown System Event code {code!r}. Read {SPEC} section 1.1."
            )
        last = self.last_system_event
        if last is not None and DAILY_ORDER.index(code) <= DAILY_ORDER.index(last):
            day = " -> ".join(DAILY_ORDER)
            raise StoryError(
                f"System Event {code!r} arrived after {last!r}, but the day runs {day}"
            )

    def end_of_spin(self) -> str:
        """The spec says a symbol missing from the pre-opening Trading Action spin starts System hours halted."""
        missing = [
            locate for locate in self.directory if locate not in self.trading_state
        ]
        for locate in missing:
            self.trading_state[locate] = "H"
        if not missing:
            return ""
        return f" {len(missing)} symbols got no Trading Action in the spin, so they start halted."

    def stock_directory(self, header: Header, msg: memoryview) -> dict[str, object]:
        self.check_new_locate(header.stock_locate)
        entry = StockDirectory.decode(header.stock_locate, msg)
        self.directory[entry.locate] = entry
        return {**entry.fields(), "story": entry.story()}

    def stock_trading_action(
        self, header: Header, msg: memoryview
    ) -> dict[str, object]:
        entry = self.directory.get(header.stock_locate)
        if entry is None:
            raise StoryError(
                f"a Stock Trading Action for locate {header.stock_locate}, which no Stock Directory gave out today"
            )
        action = StockTradingAction.decode(header.stock_locate, msg)
        if action.symbol != entry.symbol:
            raise StoryError(
                f"locate {entry.locate} is {entry.symbol!r} today, but this Stock Trading Action says {action.symbol!r}"
            )
        if action.state == "P" and entry.market not in NASDAQ_LISTED:
            raise StoryError(
                f"{entry.symbol} is paused, but the spec sends P only for Nasdaq-listed symbols "
                + f"and it is listed on {MARKET_CATEGORIES[entry.market]}"
            )
        was = self.trading_state.get(entry.locate)
        self.trading_state[entry.locate] = action.state
        in_spin = self.last_system_event == "O"
        return {**action.fields(was), "story": action.story(entry, was, in_spin)}

    def check_new_locate(self, locate: int) -> None:
        """A Stock Directory hands out each locate once a day, starting at 1."""
        if locate == 0:
            raise StoryError(
                "a Stock Directory message's Stock Locate starts at 1, got 0"
            )
        if locate in self.directory:
            raise StoryError(
                f"locate {locate} was already given to {self.directory[locate].symbol!r} today"
            )


def read_frame(buf: memoryview, pos: int) -> tuple[int, str | None]:
    """Read the length prefix at `pos`. Returns (message length, framing error or None)."""
    if pos + FRAME_LENGTH_SIZE > len(buf):
        return 0, "the file ends inside a length prefix"
    length = read_be(buf, pos, FRAME_LENGTH_SIZE)
    if length < HEADER_SIZE:
        return length, f"length {length} is shorter than the {HEADER_SIZE}-byte header"
    if pos + FRAME_LENGTH_SIZE + length > len(buf):
        return length, f"the {length}-byte message runs past the end of the file"
    return length, None


def tell_message(story: Story, msg: memoryview, pos: int, log: TextIO) -> str | None:
    """Log one message as a `message` record, or as an `error` record if the story can't tell it."""
    header = Header.decode(msg)
    common = {
        "offset": pos,
        "time": format_timestamp(header.timestamp_ns),
        "type": header.message_type,
        "locate": header.stock_locate,
        "tracking": header.tracking_number,
    }
    try:
        fields = story.tell(header, msg)
    except StoryError as error:
        record = logfmt(
            record="error",
            **common,
            length=len(msg),
            hex=bytes(msg).hex(" "),
            error=error,
        )
        _ = log.write(record + "\n")
        return str(error)
    _ = log.write(logfmt(record="message", **common, **fields) + "\n")
    return None


def walk(
    buf: memoryview, log: TextIO, limit: int | None
) -> tuple[int, Counter[str], str | None]:
    """Log every message until the end, the limit, or the first error. Returns (messages, counts, error)."""
    story = Story()
    counts: Counter[str] = Counter()
    max_messages = sys.maxsize if limit is None else limit
    pos = 0
    while pos < len(buf) and counts.total() < max_messages:
        length, error = read_frame(buf, pos)
        start = pos + FRAME_LENGTH_SIZE
        if error is not None:
            _ = log.write(logfmt(record="error", offset=pos, error=error) + "\n")
        else:
            error = tell_message(story, buf[start : start + length], pos, log)
        if error is not None:
            return counts.total(), counts, f"offset {pos}: {error}"
        counts[chr(buf[start])] += 1
        pos = start + length
    return counts.total(), counts, None


class Args(argparse.Namespace):
    # argparse keeps pre-set attributes, so these are the effective defaults.
    capture: Path = DEFAULT_CAPTURE
    log: Path | None = None
    limit: int | None = None


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    _ = parser.add_argument(
        "capture",
        nargs="?",
        type=Path,
        default=DEFAULT_CAPTURE,
        help="Capture to walk (default: %(default)s)",
    )
    _ = parser.add_argument(
        "--log",
        type=Path,
        help=f"Log file (default: {DEFAULT_LOG_DIR}/<capture>.story.log)",
    )
    _ = parser.add_argument("--limit", type=int, help="Stop after this many messages")
    args = parser.parse_args(namespace=Args())
    if args.limit is not None and args.limit <= 0:
        parser.error("--limit must be positive")

    log_path = args.log or DEFAULT_LOG_DIR / f"{args.capture.stem}.story.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    # mmap lets the OS page the capture in on demand instead of reading gigabytes into memory.
    with (
        open(args.capture, "rb") as capture,
        mmap.mmap(capture.fileno(), 0, access=mmap.ACCESS_READ) as mapped,
        open(log_path, "w", encoding="utf-8") as log,
    ):
        _ = log.write(
            logfmt(
                record="start",
                capture=args.capture,
                bytes=len(mapped),
                host_byte_order=sys.byteorder,
                itch_byte_order="big",
            )
            + "\n"
        )
        with memoryview(mapped) as buf:
            messages, counts, error = walk(buf, log, args.limit)
        _ = log.write(
            logfmt(
                record="summary",
                messages=messages,
                by_type=",".join(f"{t}:{n}" for t, n in sorted(counts.items()))
                or "none",
                stopped="error"
                if error
                else "limit"
                if args.limit == messages
                else "end",
            )
            + "\n"
        )

    print(f"{messages} messages told -> {log_path}", file=sys.stderr)
    if error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
