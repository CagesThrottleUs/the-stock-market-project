# ITCH story: learning ITCH one message type at a time

```bash
scripts/itch_story/itch_story.py                          # data/functional/functional.bin
scripts/itch_story/itch_story.py data/stress/stress.bin
scripts/itch_story/itch_story.py --limit 1000             # stop after 1000 messages
```

The script decodes only the message types written down in this file. The first message of any other type stops the
walk with an error that names the spec section to read next. The loop is:

1. Run the script. It stops at a message type we haven't learnt yet.
2. Read that section of `docs/NQTVITCHSpecification.pdf` and explain it in your own words.
3. Once that explanation is checked against the spec and the data, write it below and teach the script the type.

Each run writes `logs/<capture>.story.log` (git-ignored), including runs that stop with an error. Every line is one
[logfmt] record, so it reads as text and also parses as data:

```text
record=start capture=…/functional.bin bytes=11269366583 host_byte_order=little itch_byte_order=big
record=message offset=0 time=03:01:29.349046735 type=S locate=0 tracking=0 event=O story="Start of Messages. …"
record=message offset=14 time=03:05:04.453632235 type=R locate=1 tracking=0 symbol=A market=N … story="A is locate 1 today, …"
record=error offset=2966 time=03:05:04.454973385 type=H locate=1 tracking=0 length=25 hex="48 00 01 …" error="…"
record=summary messages=73 by_type=R:72,S:1 stopped=error
```

The capture is opened with `mmap`, so the OS pages it in as the walk reaches it instead of reading 10–40 GB into
memory.

## What we know so far

### Framing

The `.bin` files have no separator between messages. Each message is preceded by a 2-byte big-endian length, and the
next message starts right after it: `next = offset + 2 + length`. MoldUDP64 frames the messages inside each packet the
same way.

### Data types

- **Integers** are unsigned and big-endian (network byte order). Byte order only matters for integers of 2 or more
  bytes. Python's `int.from_bytes(b, "big")` reads them correctly on any host. In C++, `std::endian::native` tells you
  the host's byte order, and `std::byteswap` (C++23) converts a value when the host is little-endian (x86, Apple
  silicon).
- **Alpha** fields are ASCII, left-justified and padded on the right with spaces: think `std::array<char, N>`. They are
  sequences of single bytes, so they never need byte-order conversion.
- **Timestamps** are nanoseconds since midnight. Midnight is in New York time: in both captures the regular session
  opens (`Q`) at exactly 09:30:00.

### Common header (every message)

| Field           | Offset | Length | Type    | Meaning                                                                                  |
| --------------- | -----: | -----: | ------- | ---------------------------------------------------------------------------------------- |
| Message Type    |      0 |      1 | Alpha   | Which message this is                                                                    |
| Stock Locate    |      1 |      2 | Integer | Today's index of the stock, assigned from 1 by Stock Directory messages; 0 if not about a stock |
| Tracking Number |      3 |      2 | Integer | Nasdaq internal tracking number                                                          |
| Timestamp       |      5 |      6 | Integer | Nanoseconds since midnight (a 48-bit integer)                                            |

A locate code doesn't change during a day, but the same stock can get a different code on another day.

### `S`: System Event (spec 1.1, 12 bytes)

| Field      | Offset | Length | Type  | Notes                          |
| ---------- | -----: | -----: | ----- | ------------------------------ |
| Header     |      0 |     11 |       | Stock Locate is always 0       |
| Event Code |     11 |      1 | Alpha | One of the codes below         |

The event codes arrive in this order, once each per day:

| Code | Name                  | What it means                                                                                     |
| ---- | --------------------- | ------------------------------------------------------------------------------------------------- |
| `O`  | Start of Messages     | The feed opens. This is the first message of the day.                                             |
| `S`  | Start of System hours | Nasdaq is open and starts accepting orders. Pre-market trading runs from here until `Q`.          |
| `Q`  | Start of Market hours | Regular market hours begin: market-hours orders can now execute.                                  |
| `M`  | End of Market hours   | Regular market hours end: market-hours orders can no longer execute. Post-market runs until `E`.  |
| `E`  | End of System hours   | Nasdaq is closed and accepts no new orders today. Broken Trade and Order Delete messages can still arrive. |
| `C`  | End of Messages       | The feed closes. This is the last message of the day.                                             |

`M` is not a halt. Halts arrive as Stock Trading Action (`H`) messages. `M` doesn't delete orders either: every
deletion arrives as its own Order Delete (`D`) message.

When the events arrived in our captures (New York time):

| Capture                   | `O`      | `S`   | `Q`   | `M`   | `E`   | `C`   |
| ------------------------- | -------- | ----- | ----- | ----- | ----- | ----- |
| functional (`S112825`, Fri 2025-11-28) | 03:01:29 | 04:00 | 09:30 | 13:00 | 17:00 | 17:05 |
| stress (`S061226`, Fri 2026-06-12)     | 03:01:32 | 04:00 | 09:30 | 16:00 | 20:00 | 20:05 |

The functional day is the Friday after Thanksgiving, when US markets close early: `M` comes at 13:00 instead of 16:00,
and `E` at 17:00 instead of 20:00.

### `R`: Stock Directory (spec 1.2.1, 39 bytes)

Right after Start of Messages (`O`), Nasdaq sends one Stock Directory message for every symbol its execution system
knows today: 12,076 in functional and 12,809 in stress, all of them around 03:05, before System hours start. None arrive
later in either day. It is
reference data for the day: where the symbol is listed, what kind of security it is, and parameters that other messages
depend on (round lot, LULD tier, ETP leverage). It does **not** say whether the symbol can trade right now. That is the
job of Stock Trading Action (`H`) messages.

The `R` messages are not one block. After the first 72 in functional (63 in stress), `H` and `Y` messages for symbols
already announced start to arrive in between, so the walk stops at the first `H` (offset 2966 in functional) until `H`
is learnt.

**Stock locate.** Each `R` gives its symbol a locate code for today. In both captures the codes run 1, 2, 3, … in the
order the `R` messages arrive (alphabetical by symbol). 0 is kept for messages that aren't about a stock. Every later
message carries only the locate, so a decoder keeps an array indexed by locate instead of comparing 8-byte symbols. The
codes are only valid for the day: AAPL is locate 24 in functional and 37 in stress.

| Field                          | Offset | Length | Type    | Meaning                                                              |
| ------------------------------ | -----: | -----: | ------- | -------------------------------------------------------------------- |
| Header                         |      0 |     11 |         | Stock Locate is the code being assigned (never 0)                    |
| Stock                          |     11 |      8 | Alpha   | Symbol, e.g. `AAPL`, `BF.A`                                          |
| Market Category                |     19 |      1 | Alpha   | Where it is listed, and for Nasdaq which tier                       |
| Financial Status Indicator     |     20 |      1 | Alpha   | Nasdaq-listed only: is the issuer meeting continued listing rules?   |
| Round Lot Size                 |     21 |      4 | Integer | Shares in one round lot                                              |
| Round Lots Only                |     25 |      1 | Alpha   | `Y`: Nasdaq accepts only round lots. `N`: any size                   |
| Issue Classification           |     26 |      1 | Alpha   | Security class (spec Appendix D)                                     |
| Issue Sub-Type                 |     27 |      2 | Alpha   | Product type (spec Appendix E). Padded, so `I` arrives as `I␠`       |
| Authenticity                   |     29 |      1 | Alpha   | `P` live/production, `T` test                                        |
| Short Sale Threshold Indicator |     30 |      1 | Alpha   | `Y` on the Reg SHO threshold list, `N` not, space not available      |
| IPO Flag                       |     31 |      1 | Alpha   | `Y` set up as a new IPO, `N` not, space if not Nasdaq-listed         |
| LULD Reference Price Tier      |     32 |      1 | Alpha   | `1` or `2`, space if not available                                   |
| ETP Flag                       |     33 |      1 | Alpha   | `Y` exchange traded product, `N` not, space not available            |
| ETP Leverage Factor            |     34 |      4 | Integer | How many times the underlying's daily move, rounded down             |
| Inverse Indicator              |     38 |      1 | Alpha   | `Y` the ETP moves opposite to its underlying                         |

A single space is a real code in these fields ("not available"), so the script reads 1-byte codes without trimming them.
The same letter means different things in different fields: `Q` is Global Select (Market Category), Bankrupt (Financial
Status), Other Securities (Issue Classification) and Closed-End Funds (Sub-Type).

**Market Category and Financial Status.**

| Market Category | Listed on                   | Financial Status | Meaning                                       |
| --------------- | --------------------------- | ---------------- | --------------------------------------------- |
| `Q`             | Nasdaq Global Select Market | `N`              | Normal                                        |
| `G`             | Nasdaq Global Market        | `D`              | Deficient                                     |
| `S`             | Nasdaq Capital Market       | `E`              | Delinquent                                    |
| `N`             | NYSE                        | `Q`              | Bankrupt                                      |
| `A`             | NYSE American               | `S`              | Suspended                                     |
| `P`             | NYSE Arca                   | `G` `H` `J` `K`  | Combinations of Deficient, Delinquent, Bankrupt |
| `Z`             | Cboe BZX (BATS Z)           | `C`              | ETP creations/redemptions suspended           |
| `V`             | IEX                         | space            | Not Nasdaq-listed: ask the listing exchange   |

Financial Status is about compliance with Nasdaq's continued listing rules, not about trading. In functional, 249
Nasdaq-listed symbols are Deficient, 28 Delinquent and 10 both. The flag doesn't stop trading by itself: whether a
symbol trades comes from `H` messages. Both captures also contain
Market Category `M`, which the spec doesn't list. Only the test issue MTEST uses it.

**Round lots.** Round Lots Only is `N` for every symbol in both captures. So Nasdaq accepts odd lots (fewer shares than a
round lot) and mixed lots (e.g. 150 when the lot is 100). If it were `Y`, an order would have to be a multiple of Round
Lot Size. The lot is not always 100: higher-priced stocks get smaller lots. In functional, 11,821 symbols have 100, 238
have 40 and 17 have 10. AAPL's lot changed from 100 in functional (November 2025) to 40 in stress (June 2026).

**Issue Classification and Sub-Type.** These are descriptive. Most symbols are Other Securities (`Q`, mostly ETPs) or
Common Stock (`C`). The most common sub-types are Not Applicable (`Z`) and ETF-Index Fund Shares (`I`). The script knows
every code in Appendices D and E.

**Authenticity.** Test issues let firms check their systems end to end in production. They are real symbols with real
orders and executions. In functional, ZVZZT alone has 4,285 Add Orders, 156 executions and 27 non-cross trades. The spec
says firms shouldn't show them on public displays. There are 34 test issues in functional, and not only `Z?ZZT`: ATEST,
CTEST.\*, NTEST.\*, CBO and ZBZX are some others. We keep them in performance runs, because their messages cost the same
to process, and leave them out of market analytics.

**Short Sale Threshold Indicator.** `Y` means the security is on the Reg SHO threshold list: it has had large fails to
deliver (sales that didn't settle on time) for several days in a row. Under SEC Rule 203(b)(3), brokers must close out
those fails. It is not a ban on short selling. The short-sale price test is a separate message (`Y`). 62 symbols are
flagged in functional.

**IPO Flag.** `Y` means a Nasdaq-listed security is set up as a new IPO, which helps firms follow FINRA Rule 5131(b). 7
symbols are flagged in functional, including the test issue ZFZZT. How an IPO actually opens comes from later messages
that we haven't learnt yet.

**LULD Reference Price Tier.** This field gives only the tier. The bands themselves come from the LULD Plan, not the ITCH
spec, so check the numbers there before relying on them:

- Reference price: the average trade price over the last 5 minutes.
- Bands for prices above $3: Tier 1 is ±5% and Tier 2 is ±10%. Cheaper stocks get wider bands (±20% from $0.75 to $3),
  and bands are wider near the open and the close.
- Tier 1 is roughly the S&P 500 and Russell 1000, plus some ETPs. Everything else is Tier 2.
- Trades can't execute outside the band.
- When the best offer sits on the lower band, or the best bid on the upper band, the stock is in a Limit State. If that
  lasts 15 seconds, trading pauses for 5 minutes and reopens with an auction. The reopening price becomes the new
  reference price.

In functional, 2,421 symbols are Tier 1, 9,148 Tier 2 and 507 have no tier. Leveraged ETPs such as TQQQ and SQQQ are Tier
2 in both captures.

**ETPs.** An exchange traded product trades like a stock, but its value follows something else: usually an index,
sometimes a commodity or a currency. ETFs and ETNs are both ETPs. The Leverage Factor is how many times the underlying's
daily move the ETP aims for, rounded down (1.5x is 1), and Inverse `Y` means it moves the other way. The target resets
every day, so over several days a 3x ETP does not return 3x the index. The spec says the leverage factor is used for Tier
1 LULD bands.

Read the leverage factor only together with the ETP Flag:

- 0 means "not given", not "unleveraged". NYSE Arca-listed ETPs carry 0, both SPY (1x) and SOXL (3x).
- Nasdaq-listed ETPs carry real values: QQQ is 1, TQQQ is 3, and SQQQ is 3 with Inverse `Y`.
- 65 Nasdaq-listed symbols that are not ETPs carry 1 (Other Securities with sub-type Global Shares or Preferred Trust
  Securities).

The script checks every 1-byte code against the spec tables, plus that the locate is non-zero and unused today, the
symbol isn't empty and the round lot isn't 0. It also keeps today's locate → symbol directory for the messages that come
next.

[logfmt]: https://brandur.org/logfmt
