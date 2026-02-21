# camt2hledger

Interactive web application for categorizing CAMT.053 bank transactions and exporting to **hledger journals**, **org-mode**, **Markdown**, and **CSV**.

Parses CAMT.053 XML files (ABN AMRO and other SEPA banks), provides a web interface to categorize transactions via rules or manual overrides, and generates an hledger-compatible journal with balance assertions.

[Nederlandse documentatie](README-nl.md)

## Installation

### Nix (NixOS / Home Manager)

Try without installing:

```bash
nix run github:jajpater/camt2hledger -- ~/Documents/Taxes/2025/ABN2025/
```

Install permanently via Home Manager (`flake.nix` or `home.nix`):

```nix
{
  inputs.camt2hledger.url = "github:jajpater/camt2hledger";

  # In your outputs, where you define your Home Manager config:
  imports = [ inputs.camt2hledger.homeManagerModules.default ];
  programs.camt2hledger.enable = true;
}
```

Or as a standalone package in NixOS or Home Manager:

```nix
# NixOS (configuration.nix)
environment.systemPackages = [ inputs.camt2hledger.packages.x86_64-linux.default ];

# Home Manager
home.packages = [ inputs.camt2hledger.packages.x86_64-linux.default ];
```

### pip

```bash
pip install -e .
```

## Quick start

```bash
# Point at any directory containing CAMT XML files:
camt2hledger ~/Documents/Taxes/2025/ABN2025/

# Or run from the data directory itself:
cd ABN2026 && camt2hledger

# Options:
camt2hledger --port 8080 --host 0.0.0.0 --debug /path/to/xml/
```

## Configuration

### File locations

| File | Location | Description |
|---|---|---|
| `regels.rules` | `~/.config/camt2hledger/` | Categorization rules (shared across datasets) |
| `accounts.json` | `~/.config/camt2hledger/` | Manually added account names (shared) |
| `*.xml` | data directory | CAMT.053 XML files |
| `overrides.json` | data directory | Per-transaction manual overrides |
| `camt.journal` | data directory | Generated hledger journal |

The **data directory** is the argument to `camt2hledger` (or the current directory if omitted).

### Fallback

If `regels.rules` or `accounts.json` exists in the data directory, it takes precedence over the system config.

### Setting up the config directory

On first use, `camt2hledger` creates `~/.config/camt2hledger/` automatically.

**With Home Manager (recommended):** manage config files declaratively from your (private) NixOS config repo:

```nix
# home.nix
xdg.configFile."camt2hledger/regels.rules".source = ./camt2hledger/regels.rules;
xdg.configFile."camt2hledger/accounts.json".source = ./camt2hledger/accounts.json;
```

After `home-manager switch`, the files are symlinked into `~/.config/camt2hledger/`.

**Without Nix:** copy your files manually:

```bash
cp regels.rules accounts.json ~/.config/camt2hledger/
```

## Project structure

| File | Description |
|---|---|
| `camt2hledger/cli.py` | CLI entry point (`camt2hledger` command) |
| `camt2hledger/app.py` | Flask web interface (application factory) |
| `camt2hledger/convert.py` | CAMT.053 parser, rules parser, journal writer |
| `camt2hledger/templates/` | Jinja2 HTML templates |
| `pyproject.toml` | Package definition and dependencies (pip) |
| `flake.nix` | Nix flake: package, dev shell, Home Manager module |

## Web interface

### Pages

| Page | Description |
|---|---|
| **Transactions** (`/`) | Overview with filters (account, source, IBAN, direction, search), pagination |
| **Categorize** (`/categorize`) | Triage mode: walk through uncategorized transactions with token selection and live preview. Automatically filters accounts by debit/credit direction |
| **Rules** (`/rules`) | Rules overview with pattern, account, match count |
| **Rule editor** (`/rules/<n>`, `/rules/new`) | Edit/create rules with clickable tokens, AND/OR/NOT mode, live preview, own-account filter |
| **Categories** (`/categories`) | Manage: add, rename, delete, merge rules, totals per category, export |
| **Generate** (`/generate`) | Generate journal with options (deduplicate internal transfers), export all transactions |

### Categorization priority

1. **Override** (from `overrides.json`) — highest priority
2. **Rule match** (from `regels.rules`) — first match wins
3. **Default** (`te-categoriseren`) — fallback

### Token selection

When creating rules you can click tokens from the transaction to build a regex pattern:

| Mode | Regex | Meaning |
|---|---|---|
| **OR** | `TOKEN1\|TOKEN2` | Matches if any token is present |
| **AND** | `(?=.*TOKEN1)(?=.*TOKEN2)` | Matches only if all tokens are present |
| **NOT** | `(?!.*TOKEN1)` | Matches if the token is absent |

### Own-account filter

Rules can be restricted to transactions from a specific own account. Useful when the same counterparty needs a different category on different accounts.

### Internal transfers

Transfers between own accounts are posted to `activa:bank:abn:<IBAN>` instead of expense/income accounts. When generating the journal, the credit side can optionally be skipped to prevent double counting.

### Totals per category

The categories page shows the total amount per category (debit negative, credit positive). These totals are included in all export formats.

## Export

Transactions can be exported per category (from the categories page) or in bulk (from the generate page) in three formats:

| Format | Description |
|---|---|
| **Org** | Org-mode tables with `#+TBLFM` formula for dynamic totals (`C-c C-c` in Emacs) |
| **Markdown** | Markdown tables with bold total row |
| **CSV** | CSV with total row per section |

### Column levels

| Level | Columns |
|---|---|
| **Minimal** | Date, Amount, Counterparty, Description |
| **Standard** | Date, Amount, Counterparty, Description, Counterparty IBAN |
| **All** | Date, Amount, Currency, Direction, Counterparty, Counterparty IBAN, Description, Own IBAN, Bank Reference, Category, Source |

## CAMT.053 parser

The parser handles ABN AMRO CAMT.053 XML with support for:

- **Standard SEPA**: counterparty from `RltdPties`, description from `RmtInf/Ustrd`
- **Structured remittance** (tax authority etc.): payment reference from `RmtInf/Strd`
- **Debit card (BEA/GEA)**: merchant and location from `AddtlNtryInf`
- **SEPA structured**: name/IBAN/description from `/TRTP/.../NAME/.../REMI/...`
- **Ultimate debtor/creditor**: real counterparty for payment processors (e.g. Pay.nl)
- **Balances**: closing balances (CLBD) for hledger balance assertions
- **Stable transaction IDs**: based on `AcctSvcrRef` (bank reference), not parsed fields

## CLI usage

### Web interface

```bash
camt2hledger [data_dir] [--port PORT] [--host HOST] [--debug]
```

| Option | Default | Description |
|---|---|---|
| `data_dir` | `.` | Directory containing CAMT XML files |
| `--port` | `5000` | Web server port |
| `--host` | `127.0.0.1` | Web server host |
| `--debug` | off | Flask debug mode |

### Standalone converter (no web interface)

```bash
python3 -m camt2hledger.convert \
  --input 2025/*.xml \
  --rules regels.rules \
  --output camt.journal \
  --bank abn \
  --skip-internal-crdt
```

| Option | Default | Description |
|---|---|---|
| `--input` | (required) | One or more CAMT.053 XML files |
| `--rules` | (required) | Rules file |
| `--output` | (required) | Output journal file |
| `--bank` | `abn` | Label in account name: `activa:bank:<bank>:<IBAN>` |
| `--default-account` | `te-categoriseren` | Fallback when no rule matches |
| `--skip-internal-crdt` | off | Skip credit side of internal transfers (deduplication) |

## Verify

```bash
hledger -f camt.journal balance
hledger -f camt.journal register te-categoriseren
hledger -f camt.journal incomestatement
```

## Development

```bash
# Nix dev shell (Python + Flask available):
nix develop

# Or with pip:
pip install -e .
```
