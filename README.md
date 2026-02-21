# camt2hledger

Interactieve web-applicatie voor het categoriseren van CAMT.053 banktransacties en exporteren naar **hledger journals**, **org-mode**, **Markdown** en **CSV**.

Laadt CAMT.053 XML-bestanden (ABN AMRO), biedt een web interface om transacties te categoriseren via regels of handmatige toewijzingen, en genereert een hledger-compatibel journal met saldo-asserties.

## Installatie

### Nix (NixOS / Home Manager)

Eenmalig uitproberen zonder te installeren:

```bash
nix run github:jajpater/banktrans-to-hledger -- ~/Documenten/Belastingen/2025/ABN2025/
```

Permanent installeren via Home Manager (`flake.nix` of `home.nix`):

```nix
{
  inputs.camt2hledger.url = "github:jajpater/banktrans-to-hledger";

  # In je outputs, waar je je Home Manager config definieert:
  imports = [ inputs.camt2hledger.homeManagerModules.default ];
  programs.camt2hledger.enable = true;
}
```

Of als los package in NixOS of Home Manager:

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

Dit installeert het `camt2hledger` commando in je venv of user-omgeving.

## Quickstart

```bash
# Vanuit elke directory met CAMT XML-bestanden:
camt2hledger ~/Documenten/Belastingen/2025/ABN2025/
camt2hledger ~/Documenten/Belastingen/2025/Paypal2025/

# Of vanuit de data-directory zelf:
cd ABN2026 && camt2hledger

# Opties:
camt2hledger --port 8080 --host 0.0.0.0 --debug /pad/naar/xml/
```

### Legacy (vanuit de project-directory)

```bash
# Auto-detecteert jaarmappen (2025/, 2026/, etc.)
python3 app.py

# Specifiek jaar:
python3 app.py --year 2025
```

## Configuratie

### Waar staan welke bestanden?

| Bestand | Locatie | Beschrijving |
|---|---|---|
| `regels.rules` | `~/.config/camt2hledger/` | Categorisatieregels (gedeeld over alle datasets) |
| `accounts.json` | `~/.config/camt2hledger/` | Handmatig toegevoegde categorieën (gedeeld) |
| `*.xml` | data-directory | CAMT.053 XML-bestanden |
| `overrides.json` | data-directory | Handmatige toewijzingen per transactie |
| `camt.journal` | data-directory | Gegenereerd hledger journal |

De **data-directory** is het argument aan `camt2hledger` (of de huidige directory als je geen argument geeft).

### Fallback

Als `regels.rules` of `accounts.json` in de data-directory staat, wordt die gebruikt in plaats van de systeemconfig. Dit zorgt voor backward compatibility met de oude werkwijze (alles in dezelfde map).

### Configuratiemap aanmaken

Bij het eerste gebruik maakt `camt2hledger` automatisch `~/.config/camt2hledger/` aan. Kopieer je bestaande bestanden erheen om ze te delen:

```bash
cp regels.rules accounts.json ~/.config/camt2hledger/
```

## Projectstructuur

| Bestand | Beschrijving |
|---|---|
| `camt2hledger/` | Installeerbaar Python package |
| `camt2hledger/cli.py` | CLI entry point (`camt2hledger` commando) |
| `camt2hledger/app.py` | Flask web interface (application factory) |
| `camt2hledger/convert.py` | CAMT.053 parser, rules parser, journal writer |
| `camt2hledger/templates/` | Jinja2 HTML-templates |
| `pyproject.toml` | Package-definitie en dependencies (pip) |
| `flake.nix` | Nix flake: package, dev shell, Home Manager module |
| `app.py` | Backward-compatible wrapper (legacy) |
| `convert_camt_to_hledger.py` | Backward-compatible wrapper (legacy) |
| `attic/` | Oude bestanden (BankTrans CSV-converter, etc.) |

## Web interface

### Pagina's

| Pagina | Beschrijving |
|---|---|
| **Transacties** (`/`) | Overzicht met filters (categorie, bron, IBAN, richting, zoek), paginering, inline categorisering |
| **Categoriseren** (`/categorize`) | Triage-modus: ongecategoriseerde transacties doorlopen met token-selectie en live preview. Filtert automatisch op uitgaven/inkomsten op basis van richting |
| **Regels** (`/rules`) | Regeloverzicht met patroon, categorie, aantal matches |
| **Regeleditor** (`/rules/<n>`, `/rules/new`) | Regel bewerken/aanmaken met klikbare tokens, AND/OR/NOT modus, live preview, eigen-rekening filter |
| **Categorieën** (`/categories`) | Beheer: toevoegen, hernoemen, verwijderen, regels samenvoegen, totaalbedragen, export per categorie |
| **Genereren** (`/generate`) | Journal genereren met opties (deduplicatie interne overboekingen), export alle transacties |

### Categorisatie-prioriteit

1. **Override** (uit `overrides.json`) — hoogste prioriteit
2. **Rule match** (uit `regels.rules`) — eerste match wint
3. **Default** (`te-categoriseren`) — fallback

### Token-selectie

Bij het aanmaken van regels kun je tokens uit de transactie aanklikken om een regex-patroon te bouwen:

| Modus | Regex | Betekenis |
|---|---|---|
| **OF** | `TOKEN1\|TOKEN2` | Matcht als een van de tokens voorkomt |
| **EN** | `(?=.*TOKEN1)(?=.*TOKEN2)` | Matcht alleen als alle tokens voorkomen |
| **NIET** | `(?!.*TOKEN1)` | Matcht als het token niet voorkomt |

### Eigen-rekening filter

Regels kunnen beperkt worden tot transacties van een specifieke eigen rekening. Handig als dezelfde tegenpartij op verschillende rekeningen een andere categorie moet krijgen.

### Interne overboekingen

Overboekingen tussen eigen rekeningen worden geboekt op `activa:bank:abn:<IBAN>` in plaats van uitgaven/inkomsten. Bij het genereren van het journal kan optioneel de CRDT-kant worden overgeslagen om dubbeltelling te voorkomen.

### Totalen per categorie

De categoriepagina toont het totaalbedrag per categorie (DBIT negatief, CRDT positief). Dit totaal wordt ook meegenomen in alle exportformaten.

## Export

Transacties kunnen geexporteerd worden per categorie (vanuit de categoriepagina) of als geheel (vanuit de genereerpagina) in drie formaten:

| Formaat | Beschrijving |
|---|---|
| **Org** | Org-mode tabellen met `#+TBLFM` formule voor dynamisch totaal (`C-c C-c` in Emacs) |
| **Markdown** | Markdown-tabellen met vetgedrukte totaalrij |
| **CSV** | CSV met totaalrij per sectie |

Elke export bevat een totaalrij onderaan elke categorie-sectie met het berekende bedrag.

### Kolomniveaus

| Niveau | Kolommen |
|---|---|
| **Minimaal** | Datum, Bedrag, Tegenpartij, Omschrijving |
| **Standaard** | Datum, Bedrag, Tegenpartij, Omschrijving, Tegenpartij IBAN |
| **Alles** | Datum, Bedrag, Valuta, Richting, Tegenpartij, Tegenpartij IBAN, Omschrijving, Eigen IBAN, Bankreferentie, Categorie, Bron |

### Org-mode totaalformule

In de org-export bevat elke tabel een voorberekend totaal en een `#+TBLFM`-formule:

```
#+TBLFM: @>$2=vsum(@I..@II);%.2f
```

Open het bestand in Emacs en druk `C-c C-c` op de formule om het totaal te herberekenen en te verifiëren.

## CAMT.053 parser

De parser verwerkt ABN AMRO CAMT.053 XML met ondersteuning voor:

- **Standaard SEPA**: tegenpartij uit `RltdPties`, omschrijving uit `RmtInf/Ustrd`
- **Gestructureerde remittance** (Belastingdienst e.a.): betalingskenmerk uit `RmtInf/Strd`
- **Betaalpas (BEA/GEA)**: winkel en locatie uit `AddtlNtryInf`
- **SEPA gestructureerd**: naam/IBAN/omschrijving uit `/TRTP/.../NAME/.../REMI/...`
- **Ultimate debtor/creditor**: echte tegenpartij bij payment processors (Pay.nl e.d.)
- **Saldo's**: sluitbalansen (CLBD) voor hledger balance assertions
- **Stabiele transactie-ID's**: gebaseerd op `AcctSvcrRef` (bankreferentie), niet op geparsede velden

## CLI-gebruik

### Web interface

```bash
camt2hledger [data_dir] [--port PORT] [--host HOST] [--debug]
```

| Optie | Default | Beschrijving |
|---|---|---|
| `data_dir` | `.` | Directory met CAMT XML-bestanden |
| `--port` | `5000` | Poort voor de webserver |
| `--host` | `127.0.0.1` | Host voor de webserver |
| `--debug` | uit | Flask debug mode |

### Standalone converter (zonder web interface)

```bash
python3 -m camt2hledger.convert \
  --input 2025/*.xml \
  --rules regels.rules \
  --output camt.journal \
  --bank abn \
  --skip-internal-crdt
```

| Optie | Default | Beschrijving |
|---|---|---|
| `--input` | (verplicht) | Een of meer CAMT.053 XML-bestanden |
| `--rules` | (verplicht) | Rules file |
| `--output` | (verplicht) | Output journal bestand |
| `--bank` | `abn` | Label in accountnaam: `activa:bank:<bank>:<IBAN>` |
| `--default-account` | `te-categoriseren` | Fallback als geen regel matcht |
| `--skip-internal-crdt` | uit | CRDT-kant van interne overboekingen overslaan |

## Verifiëren

```bash
hledger -f camt.journal balance
hledger -f camt.journal register te-categoriseren
hledger -f camt.journal incomestatement
```

## Ontwikkelen

```bash
# Nix dev shell (Python + Flask beschikbaar):
nix develop

# Of met pip:
pip install -e .
```
