# CHANGELOG

This document is the one that would act as a marker for history of the changes that have been introduced to the project.
The core goal is communication of this project as a lifetime.

## 2026-12-08

`scripts/get_itch_data.py` downloads a capture over several connections at once. Nasdaq's server limits each connection
to about 0.1–1 MB/s, while the same machine gets about 10 MB/s from other US servers. The script now splits the file
into 8 MiB byte ranges and fetches them over 6 connections (`--connections` to change it). That took the functional
capture from about 0.3 MB/s, or 4 hours, to about 5 MiB/s, or 15 minutes.

- Each finished range is listed in a `.part.done` file next to the `.part`, so a rerun fetches only the missing ranges.
  A `.part` from the old single-connection script is picked up as it is.
- A failed request is retried from the byte it reached, up to 5 times in a row without progress.
- Every response must say the server's copy has the size the script expects.
- Ctrl-C (even twice) stops within 3 seconds without a traceback, keeping every finished range.
- Progress is a tqdm-style bar, redrawn 5 times a second, with elapsed time, time left and the speed over the last 10
  seconds. When stderr isn't a terminal, it prints a plain line every 30 seconds instead.
- Each read is 256 KiB instead of 100 MiB. A read waits until its buffer is full, so before, at about 1 MB/s, the first
  progress line took about 100 seconds.
- After the download it runs `scripts/decompress.py`, so `data/functional/functional.bin` exists without a second step
  (before, `itch_story.py` failed with `FileNotFoundError` until you remembered to decompress). An existing `.bin` is
  kept unless `--force`; a complete `.txt.gz` with no `.bin` is just decompressed (about 20 s for functional).
  `--no-decompress` keeps only the `.txt.gz`.

`scripts/itch_story/README.md` now defines the LULD band and the auction collar before using them. The band is the
range every trade must stay in during normal trading, set by the LULD Plan from the average price of the last 5
minutes. The collar is a floor and a ceiling for the one price a reopening auction clears at, set by the listing
exchange. If the auction's price is outside the collar, the auction waits 5 more minutes and the collar widens. A new
table compares the two, and NXTT's pause shows how the collar is built from the band.

## 2026-12-07

`scripts/itch_story/itch_story.py` now tells the Stock Trading Action (`H`) message (#24). Each `H` gives a symbol's
trading state: Halted, Paused (LULD, Nasdaq-listed only), Quotation only, or Trading, plus an Appendix C reason. The
script keeps every symbol's state for later messages. A symbol missing from the pre-opening spin starts halted when
System hours begin, as the spec says. Every `H` in both captures (12,165 and 12,979) decodes and passes the checks.

`scripts/itch_story/README.md` explains the spin, halts vs. pauses, the quote-only window and the reopening auction (halt
cross), with examples from the captures: a news halt reopened by auction, a 25-minute LULD pause with five collar
extensions, and an IPO. The collar and extension rules come from Nasdaq's rules, and the captures match every number.
Some findings:

- A pause on another exchange's listing arrives as `H` with no reason.
- A halt or pause doesn't clear the book: adds and deletes keep arriving, and the only executions are the auction's
  fills.
- `H` doesn't always mean a change: the stress IPO got `H` twice.

The LULD notes under `R` no longer say bands are wider near the open: they double only from 15:35. The walk now stops
at the first Reg SHO (`Y`) message.

## 2026-12-04

`scripts/itch_story/itch_story.py` now tells the Stock Directory (`R`) message, the second type of the day (#24). Each
`R` gives a symbol its locate code for the day plus reference data: listing market, Nasdaq listing compliance, round lot,
security type, test or production, Reg SHO threshold, IPO, LULD tier and ETP leverage. Every `R` in both captures
(12,076 and 12,809) decodes and passes the checks. `scripts/itch_story/README.md` explains each field with what the
captures show. Locate codes change between days (AAPL is 24, then 37). Test issues do trade (ZVZZT has 4,285 adds and
156 executions). Market Category `M` appears even though the spec doesn't list it. A leverage factor of 0 means "not
given", not "unleveraged". `R` messages interleave with Stock Trading Action (`H`), so the walk now stops at the first `H`.

The scan-build gate in `scripts/pre-push.sh` now runs `alpha.cplusplus.InvalidatedIterator` (#27). That checker needs
`-analyzer-config aggressive-binary-operation-simplification=true`. Without it the analyzer stopped with an error on
every file, so nothing was analysed, and the gate still reported success. The option is now passed, and a planted
use-after-`erase` is reported. The gate also fails when scan-build leaves a `failures/` directory, because
`--status-bugs` only counts bugs, not files the analyzer couldn't analyse.

## 2026-11-25

Started learning ITCH by walking the captures instead of reading the spec cover to cover (#24).
`scripts/itch_story/itch_story.py` maps the capture with `mmap`, follows the 2-byte length prefixes, and writes one
logfmt line per message to a git-ignored `logs/<capture>.story.log`. It decodes only the message types written down in
`scripts/itch_story/README.md`, next to the script. Any other type stops the walk with an error naming the spec section
to learn next, and the log is
still written. So far it knows the common header and System Event (`S`). Both captures run `O → S → Q → M → E → C`, and
the functional capture is the Black Friday early close (`M` at 13:00).

Added Nasdaq's network protocol specifications to `docs/`: MoldUDP64 (`network-moldudp64.pdf`), the UDP transport that
carries ITCH messages; SoupBinTCP (`network-soupbintcp.pdf`), its TCP counterpart; and the ITCH compression notes
(`network-itchcompression.pdf`). The `.bin` captures frame messages the same way a MoldUDP64 packet does: a 2-byte
big-endian length before every message, with no delimiter between messages.

Where LLVM lives on a machine now comes from the user preset's `CMAKE_PREFIX_PATH`, not from shell exports (#9).
Homebrew's llvm caveats suggest exporting `LDFLAGS`, `CPPFLAGS` and `CMAKE_PREFIX_PATH`. CMake copied the `LDFLAGS` into
each build directory's cache on its first configure, ignored `CPPFLAGS` altogether, and the project needed none of them.
The first configure now warns when shell flags are about to be stored in the cache.

`CMakeLists.txt` finds `clang-format`, `clang-tidy` and `scan-build` with `find_program`. It searches
`CMAKE_PREFIX_PATH` first, then the compiler's directory, then `PATH`. `scripts/pre-push.sh` uses whatever CMake found
for the chosen preset. Before this, scan-build always came from `PATH` and could be a different LLVM version from the
compiler. The scan-build gate also failed whenever LLVM's `bin/` wasn't on `PATH`. Under scan-build the compiler is
`libexec/c++-analyzer`, and CMake looks for `clang-scan-deps` only next to the compiler and on `PATH`. `pre-push.sh` now
passes it the `clang-scan-deps` found next to the real compiler.

While verifying this I found that scan-build silently skips one of the checkers we enable (#27). Planted bugs are still
caught, so the gate isn't blind, but that checker never runs.

Found along the way for #11: Homebrew clang can't locate its own `libc++.modules.json`, so `import std` will need
`CMAKE_CXX_STDLIB_MODULES_JSON`.

## 2026-11-17

Builds now go through CMake presets (#20). `CMakePresets.json` holds the shared Ninja presets (`debug`, `release`,
`relwithdebinfo`, `clang-tidy`, `scan-build` and a `ci` workflow) that build into `build/<preset>`. Machine-specific
choices, such as which compiler to use, live in a git-ignored `CMakeUserPresets.json` started from
`CMakeUserPresets.json.example`.

The hardcoded Homebrew compiler paths are gone from `CMakeLists.txt`. Setting them after `project()` had quietly
disabled the scan-build gate: it reported "No bugs found" even with a planted null dereference. The gate catches it
again. `scripts/pre-push.sh` now uses the same presets as everyone else and takes its compilers from a preset
(`--preset` / `PRE_PUSH_PRESET`) instead of hardcoded paths.

The warning policy (`-Weverything` as errors, `-std=c++23`) moved from `.clangd` into `CMakeLists.txt`. Until now
only the editor enforced it; the build, clang-tidy and scan-build never saw it. clangd picks the flags up from the
compilation database of whichever preset you point it at.

## 2026-11-12

Added a full automation of downloading and decompression of the market data downloaded from the EMI server - which would
allow me to repeat this later on a new system without worrying about finding and downloading from alternate sources.

Post this automation - I am going to spend time on actually building the architecture and understanding how to build the
proper solution that passes the functional test.

## 2026-11-08

The README.md has been updated to current state where we have pointed out what we currently have in the project itself.

Next important task is to get the relevant market data and specifications on what these data are guaranteed to do - on
whose basis we will have to create the system architecture.

Data is being downloaded from: [EMI Server](https://emi.nasdaq.com/ITCH/Nasdaq%20ITCH/) and I have downloaded two of the
many - `S112825-v50.txt.gz` for Normal testing and `S061226-v50.txt.gz` for stress testing.

I have also added the document architecture that I am going to use to build more of the project.

## 2026-11-07

I have completed issue #3 of the project. This issue primarily involved understanding the different tools that a project
can use in their work. It was a good way of using AI as well to learn more on how to question and expand my own
understanding and learning by doing and actually challenging and creating more friction and trying to overcome that.

The tools that have been initially selected for the job is - clang-format, clang-tidy, clang static analyzer, clangd. I
also searched on CodeScene, Repowise, SonarQube, Doxygen & MrDocs.

A key thing that I have noticed is that I am actually not moving forward with actually creating and completing a quant
project and optimizing the repository for the core goal of having Quant information. Learning by doing is what matters
the most and I have been skipping that. I will lock in the README.md next and we will have a full idea where to go next
and what the challenge is going to be.

## 2026-09-17

Today marks the day that the project was created and we are moving forward to build. For this we are going to create a
new build that is basically Hello World.
