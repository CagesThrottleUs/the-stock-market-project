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
record=message offset=2966 time=03:05:04.454973385 type=H locate=1 tracking=0 symbol=A state=T was=none … story="A can trade …"
record=error offset=2993 time=03:05:04.455016880 type=Y locate=1 tracking=0 length=20 hex="59 00 01 …" error="…"
record=summary messages=74 by_type=H:1,R:72,S:1 stopped=error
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
already announced start to arrive in between, so the walk stops at the first `Y` (offset 2993 in functional) until `Y`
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
- Bands are recalculated when the reference price moves 1% or more, and only during regular market hours (09:30–16:00).
- Bands for prices above $3: Tier 1 is ±5% and Tier 2 is ±10%. Cheaper stocks get wider bands (±20% from $0.75 to $3).
  From 15:35 to 16:00 the bands double for Tier 1, and for Tier 2 at $3 or less.
- Tier 1 is roughly the S&P 500 and Russell 1000, plus some ETPs. Everything else is Tier 2.
- Trades can't execute outside the band.
- When the national best offer (the lowest ask on any US exchange) sits on the lower band, or the national best bid on
  the upper band, the stock is in a Limit State. Bands are frozen while it lasts. If it lasts 15 seconds, trading
  pauses for at least 5 minutes and reopens with an auction. The reopening price becomes the new reference price. How
  this shows up in ITCH is under `H` below.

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

### `H`: Stock Trading Action (spec 1.2.2, 25 bytes)

`R` says what a symbol is. `H` says whether it can trade right now. Nasdaq sends one for every symbol before System hours
start (the spin), and after that only when a symbol's state changes.

| Field         | Offset | Length | Type  | Notes                                                          |
| ------------- | -----: | -----: | ----- | -------------------------------------------------------------- |
| Header        |      0 |     11 |       | Stock Locate is a code a Stock Directory gave out today        |
| Stock         |     11 |      8 | Alpha | The same symbol as that locate's `R`                           |
| Trading State |     19 |      1 | Alpha | One of the states below                                        |
| Reserved      |     20 |      1 | Alpha | A space in all 25,144 `H` messages of both captures            |
| Reason        |     21 |      4 | Alpha | Appendix C code, left-justified: `T1␠␠`, `LUDP`, or 4 spaces   |

| State | Name           | What it means                                                                                  |
| ----- | -------------- | ---------------------------------------------------------------------------------------------- |
| `H`   | Halted         | Halted on every US market. Nothing executes.                                                   |
| `P`   | Paused         | LULD (Limit Up-Limit Down) pause on every US market. Sent only for Nasdaq-listed symbols.      |
| `Q`   | Quotation only | Orders can be entered and are displayed, but nothing executes until an auction opens it.       |
| `T`   | Trading        | Trading on Nasdaq.                                                                             |

**The spin.** Between `O` and `S` Nasdaq sends a `T` for every symbol that can trade from 04:00, and an `H` for symbols
that start the day halted. The spec says a symbol missing from the spin starts halted, so the script marks those halted
when `S` arrives.

| Capture    | `R`    | Spin `T` | Spin `H` | Not in the spin                                                       |
| ---------- | -----: | -------: | -------: | --------------------------------------------------------------------- |
| functional | 12,076 |   12,041 |       26 | 9 test issues (`CTEST.*`, `NTEST.*`)                                  |
| stress     | 12,809 |   12,760 |       39 | The same 9, four FITB preferreds (`FITB-A` …) and the IPO `SPCX`      |

No symbol appears twice in the spin. A `T` means "can trade from the start of System hours", which is pre-market, not
"trading now". No Add Order arrives before `S`. The first arrives 1.03 ms after it in functional and 0.32 ms in stress.

**How states change after `S`.** Each pair is (old state → new state), counted per symbol:

| Capture    | `T→P` | `P→T` | `T→H` | `H→T` | `H→Q` | `Q→T` | `H→H` |
| ---------- | ----: | ----: | ----: | ----: | ----: | ----: | ----: |
| functional |    35 |    35 |    18 |     4 |     3 |     3 |     0 |
| stress     |    70 |    70 |    17 |    10 |     6 |     6 |     1 |

So a message usually means a change, but not always: the stress IPO SPCX got `H` twice. The script doesn't require a
change.

**Why trading stops.** The reason code tells you which kind of stop it is:

| Purpose                                     | State | Reason codes                                       | Decided by                 |
| ------------------------------------------- | ----- | -------------------------------------------------- | -------------------------- |
| Everyone sees material news at the same time | `H`  | `T1` news pending, `T2` news out, `T3` resume times | Listing exchange           |
| Stop manipulation or fraud                   | `H`  | `H10` SEC suspension, `H11`, `H4`, `H9`, `T12`     | SEC or listing exchange    |
| Price moving too fast in one stock          | `P`   | `LUDP`, `LUDS`                                     | Automatic (LULD)           |
| Market-wide fall                            | `H`   | `MWC1`–`MWC3`, `MWC0`, resumed with `MWCQ`         | Automatic, all US markets  |
| Technical or operational problem            | `H`   | `O1`, `T6`                                         | Exchange operations        |
| Not trading yet                             | `H`   | `IPO1`, released with `IPOQ`                       | Listing process            |

**Halt vs. pause.** A halt has no fixed length (market-wide circuit breaker levels 1 and 2 are 15 minutes). A pause is
the automatic LULD stop: at least 5 minutes, and longer if the auction can't find a price (NXTT's lasted 25). Pauses
happen only during regular market hours. All 105 `P` messages arrived after 09:30, while halts arrive any time: LIXTW
was halted with `T12` at 09:20. Nasdaq sends `P` only for Nasdaq-listed symbols (true for every `P` in both captures). A
pause on another exchange's listing arrives as `H` with no reason: LRGC and BDCX (NYSE Arca) got `H` at 09:32 and `T`
exactly 5 minutes later.

**Reopening.** Nasdaq opens IPOs and reopens halted or paused symbols with an auction called the halt cross:

- The symbol sits in a display-only window. Orders are accepted and shown, but nothing matches.
- Net Order Imbalance Indicator (`I`) messages publish the price the auction would clear at.
- LULD Auction Collar (`J`) messages give the price range the auction may clear in.
- At the end, one Cross Trade (`Q`, cross type `H`) message gives the price and shares, after the `C` fills of each
  order. The `T` carries the same nanosecond timestamp as the cross (all 99 crosses in both captures).

For a halt, the window is the `Q` state: `H → Q → T`. For a Nasdaq-listed LULD pause, the `P` state is the window: `P →
T` with no `Q`. An `H → T` with no `Q` is usually another exchange's listing, which that exchange reopens.

Examples from the captures:

```text
PMN   (functional, news halt)  spin H → 08:55 Q (T3), J collar 6.24–8.24 → 09:00:00.001 cross 8 sh @ 6.71 → T
PLRZ  (functional, news halt)  spin H → 08:55 Q (T3) → 09:00:00.001 T, no cross: nothing matched
SPCX  (stress, IPO)            no spin entry → H at 04:00 and 07:00 → 09:50 Q (IPOQ) → 11:46:45 T
NXTT  (functional, LULD)       09:42:13 P (LUDP) → 5 extensions → 10:07:39 cross 15,082 sh @ 11.80 → T
```

**Band vs. collar.** These are two different price ranges, used at different times:

|                 | LULD band                                          | Auction collar                                          |
| --------------- | -------------------------------------------------- | ------------------------------------------------------- |
| What it limits  | Every trade during continuous trading              | The one price the reopening auction clears at           |
| When it applies | While the stock trades normally                    | Only during a halt or pause, until the auction          |
| Who sets it     | The LULD Plan, the same on every exchange          | The listing exchange (Nasdaq, for its own listings)     |
| Built from      | Average trade price of the last 5 minutes ± tier % | Pause: the band that was hit. Halt: Nasdaq's last trade |
| In ITCH         | No                                                 | Yes, in `J` messages                                    |

A collar is a floor price and a ceiling price. The auction trades every share at one price: the price that matches
the most shares. That price must be at least the floor and at most the ceiling. If it's above the ceiling or below the
floor, the auction doesn't happen yet. The pause is extended by 5 minutes and the ceiling is raised (or the floor
lowered), which "widens" the collar. Nasdaq can't just trade at the ceiling instead: if NXTT's sellers won't accept less
than 11.80, trading at 9.60 would match no shares.

The band comes first and the collar is built from it. For NXTT:

```text
continuous trading   LULD reference 8.31, Tier 2 ±10%            → band 7.48–9.14
limit state          best bid stuck at the upper band, 9.14       → band frozen at 7.48–9.14
15 s later           pause: no trading, so the band stops mattering
collar               upper = frozen band 9.14 + 5% = 9.60, lower = the other band, 7.48
auction              clears at 11.80 after 5 extensions           → new band built around 11.80
```

"Frozen" means the band stops being recalculated. Trades at 9.14 would otherwise pull the 5-minute average up, so the band
would creep up with the price and the 15-second clock would never mean anything. The price the stock is stuck at during
the limit state is the band, so the collar's reference is that same number.

**Collars and extensions.** These come from Nasdaq's rules (Rule 4120, Rule 4753 and an SEC approval order of February
2025), not the ITCH spec. Our captures agree with every number:

- LULD pause: the reference price is the band that was hit. The collar on that side is the reference ± 5% ($0.15 if the
  reference is $3 or less), and the other side is the opposite band. If the auction can't clear inside the collar, the
  pause is extended by 5 minutes and that side widens by another 5% of the first reference price. There's no limit on
  extensions, and from the second one the symbol is released as soon as there is no imbalance.
- Halt: the reference price is Nasdaq's last trade (or the previous close). The collar is ± the greater of $1 or 10%
  ($0.50 at $1 or less), so PMN at 7.24 got ±$1.00. The window is 5 minutes for news and regulatory halts, 15 for
  market-wide circuit breakers and 10 for IPOs, and it can be extended too. None of our halts needed it.
- The auction price: maximise the shares executed; then minimise the imbalance; then the price at which shares remain
  unexecuted; then the price closest to Nasdaq's last trade before the halt (or the previous close).

NXTT's collar, with the reference fixed at its upper band, 9.14:

| Time     | Extension | Lower | Upper |
| -------- | --------: | ----: | ----: |
| 09:42:13 |         0 |  7.48 |  9.60 |
| 09:47:13 |         1 |  7.48 | 10.06 |
| 09:52:13 |         2 |  7.48 | 10.52 |
| 09:57:13 |         3 |  7.48 | 10.98 |
| 10:02:13 |         4 |  7.48 | 11.44 |
| 10:07:13 |         5 |  7.48 | 11.90 |

The auction can clear outside the LULD band: NXTT reopened at 11.80 with an upper band of 9.14. During the pause its book
was crossed (bids up to $15, asks from $9), because nothing matches until the cross.

**What led to NXTT's pause.** Rebuilt from Nasdaq's own book. The limit state itself is decided on the national best bid,
which ITCH doesn't carry, so ITCH alone can't tell you when a symbol enters one:

```text
09:41:46.363  best bid 9.14 (the upper band)
09:41:50.715  sellers fill every bid at 9.14, best bid drops to 8.78   → limit state over
09:41:56.215  a bid at 9.14 is filled at once, twice                    → in and out again
09:41:57.897  best bid 9.14, nobody sells to it; asks stay at 9.17
09:42:13.814  P (LUDP), about 15.9 s later
```

**What it means for the order book.** A halt or pause doesn't clear the book. In functional, symbols in `H` received
5,023 adds and 5,400 deletes, and symbols in `P` 96,801 adds. No `E` execution arrived for a symbol in `H`, `P` or `Q`.
The only executions were the auctions' `C` fills (166 in `P`, 1 in `Q`), just before the `T`.

**Reasons.** The spec says Nasdaq only "attempts" to give one, so the state is what counts and the reason is
information. Every `T` in both captures had no reason. Appendix C has two lists:

- Stopping: `T1` `T2` `T5` `T6` `T8` `T12` `H4` `H9` `H10` `H11` `O1` `LUDP` `LUDS` `MWC0`–`MWC3` `IPO1` `M1` `M2`.
- Releasing: `T3` `T7` `R1` `R2` `R4` `R9` `C3` `C4` `C9` `C11` `MWCQ` `IPOQ` `IPOE`.

| Reason          | functional          | stress              |
| --------------- | ------------------- | ------------------- |
| none (4 spaces) | 12,083 `T`, 35 `H`  | 12,846 `T`, 53 `H`  |
| `LUDP`          | 35 `P`              | 70 `P`              |
| `T1`            | 8 `H`               | 4 `H`               |
| `T3`            | 3 `Q`               | 5 `Q`               |
| `T12`           | 1 `H`               | 0                   |
| `IPOQ`          | 0                   | 1 `Q`               |

The script checks that the locate was given out today and has the same symbol, that the state, Reserved and reason are
known codes, and that `P` is only sent for Nasdaq-listed symbols. It keeps each symbol's state for the messages that come
next.

[logfmt]: https://brandur.org/logfmt
