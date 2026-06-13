# XBRL Generator - Handoff Document for Claude Code

## Project Overview

This is a **generalized XBRL generator framework** for Indian MCA C&I Taxonomy 2016 filings. It generates MCA-compliant XBRL instance documents from structured company configuration (JSON) and financial data (Excel).

**Current State:** MVP complete and tested. Generates valid XML structure matching real MCA filings.

---

## Quick Context for Claude Code

### What This Tool Does
1. Takes company details (CIN, directors, auditors, shareholders) from JSON config
2. Takes financial data (balance sheet, P&L, cash flow) from Excel template  
3. Generates XBRL XML with 160+ contexts, dimensional data, and facts
4. Validates against business rules (balance sheet equation, mandatory elements)
5. Outputs MCA-compliant XBRL ready for submission

### Target Users
- CA firms filing XBRL for clients
- Companies with in-house compliance teams
- Financial software vendors integrating XBRL generation

---

## Architecture Summary

```
xbrl_generator/
├── generator.py              # Main XBRLGenerator orchestrator class
├── cli.py                    # Command-line interface (argparse)
├── config/
│   └── namespaces.py         # ICAI Taxonomy 2016 namespace definitions
├── models/                   # Python dataclasses (no pydantic)
│   ├── company.py            # CompanyConfig, Director, Auditor, Shareholder
│   ├── context.py            # XBRLContext, DimensionMember, PeriodType
│   ├── fact.py               # XBRLFact, TextBlockFact, factory functions
│   └── unit.py               # XBRLUnit, standard units (INR, shares, pure)
├── parsers/
│   ├── config_parser.py      # JSON/YAML → CompanyConfig
│   └── excel_parser.py       # Excel → FinancialDataRow list
├── mappers/
│   ├── element_mapper.py     # Description → XBRL element (fuzzy match)
│   └── dimension_mapper.py   # Dimension axis/member configuration
├── generators/
│   ├── context_generator.py  # Creates 160+ contexts (base + dimensional)
│   ├── fact_generator.py     # Creates facts from company + financial data
│   └── xml_builder.py        # Final XML assembly using lxml
├── validators/
│   └── business_rules.py     # Balance sheet validation, mandatory checks
├── mappings/                 # External JSON config (easily updatable)
│   ├── element_mappings.json      # 50+ XBRL element mappings
│   ├── dimension_mappings.json    # 14 dimension configurations
│   └── mandatory_elements.json    # Required elements + balance rules
└── templates/
    ├── sample_company_config.json
    └── financial_data_template.xlsx
```

---

## Key Technical Decisions

### 1. Dataclasses over Pydantic
We use Python standard library `dataclasses` instead of pydantic because pydantic wasn't available in the build environment. All models are in `models/` directory.

### 2. Namespace Configuration (CRITICAL)
The ICAI taxonomy uses `icai.org` domain, NOT `mca.gov.in`:
```python
"in-gaap": "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap"
"in-ca": "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-ca"
```
Taxonomy schema URL (mca.gov.in): `http://www.mca.gov.in/XBRL/2016/07/26/Taxonomy/CnI/in-ci-ent-2016-03-31.xsd`

### 3. Context ID Patterns
- Base contexts: `D_CY` (duration current year), `I_CY` (instant current year), `D_PY`, `I_PY`, `I_PPY`
- Dimensional: `I_CY_EquityShares1Member`, `I_CY_SecuredBorrowingsMember_TermLoansFromBanksMember`
- Typed dimensions: `I_CY_Director1`, `I_CY_Auditor1`, `I_CY_RelatedParty1`

### 4. External Mapping Files
Element and dimension mappings are in JSON files (`mappings/`) so they can be updated without code changes. Useful for:
- Adding new taxonomy elements
- Adjusting fuzzy matching patterns
- Configuring additional dimensional breakdowns

---

## File Locations

### User Has Access To
These files are available from the previous chat session:
- `/mnt/user-data/outputs/xbrl_generator.zip` - Complete package
- `/mnt/user-data/outputs/financial_data_template.xlsx` - Excel input template
- `/mnt/user-data/outputs/sample_xbrl_output.xml` - Sample generated output
- `/mnt/user-data/outputs/sample_xbrl.xml` - Reference XBRL from real filing (470KB)

### Reference Documents (in outputs/)
- `Generalized_XBRL_Generator_Plan.md` - Original design document
- `XBRL_XML_Analysis_and_Updated_Plan.md` - Structure analysis
- `XBRL_Generator_Implementation_Summary.md` - Implementation notes

### User's Local Taxonomy Files
The user mentioned having taxonomy files at:
```
/Users/lakshmanan/Downloads/XBRL-All/XML generator/taxonomy
```
These can be used for XSD schema validation.

---

## How It Works (Data Flow)

```
1. Load Config
   company_config.json → ConfigParser → CompanyConfig dataclass

2. Load Financial Data  
   financials.xlsx → ExcelParser → List[FinancialDataRow]

3. Generate Contexts
   CompanyConfig → ContextGenerator → List[XBRLContext] (160+)
   - 5 base period contexts
   - Share capital dimensional contexts
   - Borrowings 3-axis dimensional contexts
   - Fixed assets 3-axis dimensional contexts
   - Typed dimension contexts (directors, auditors, shareholders)

4. Generate Facts
   FinancialDataRow → ElementMapper → XBRLFact
   CompanyConfig → FactGenerator → company identification facts

5. Validate
   List[XBRLFact] → BusinessRulesValidator → List[ValidationError]
   - Mandatory element checks
   - Balance sheet equation (Assets = Equity + Liabilities)
   - Conditional mandatory (if TangibleAssets > 0, need DepreciationExpense)

6. Build XML
   XBRLContext + XBRLUnit + XBRLFact → XMLBuilder → XBRL XML string
   - Uses lxml for XML generation
   - Proper namespace handling
   - UTF-8 encoded output
```

---

## Current Test Results

Last test run produced:
- **160 contexts** (5 base + dimensional + typed)
- **26 facts** (11 company + 15 financial from test data)
- **96KB XML output**
- **1 validation error** (missing mandatory elements - expected for sparse test data)
- XML structure matches reference `sample_xbrl.xml`

---

## Dependencies

```
openpyxl>=3.0.0   # Excel parsing (installed: 3.1.5)
lxml>=4.0.0       # XML generation (installed: 6.0.2)
PyYAML>=5.0       # YAML config support (optional)
```

No pydantic, no external validation libraries.

---

## Usage Examples

### Python API
```python
from xbrl_generator import XBRLGenerator
from xbrl_generator.parsers import ConfigParser

config = ConfigParser.parse("company_config.json")
generator = XBRLGenerator(config)
generator.load_financial_data("financials.xlsx")
result = generator.generate("output.xml")

if result.success:
    print(f"Generated {result.fact_count} facts in {result.context_count} contexts")
else:
    for error in result.validation_errors:
        print(f"Error: {error.message}")
```

### CLI
```bash
# Generate XBRL
python -m xbrl_generator generate \
    --config company_config.json \
    --financial-data financials.xlsx \
    --output output.xml

# Validate existing XBRL
python -m xbrl_generator validate --input output.xml

# Create template files
python -m xbrl_generator template --type config --output config.json
python -m xbrl_generator template --type excel --output template.xlsx
```

---

## Known Limitations & Gaps

### 1. No XSD Schema Validation
Currently validates business rules only. Does not validate against actual taxonomy XSD files. User has taxonomy files locally that could be integrated.

### 2. Text Block Parsing Not Implemented
The XBRL spec includes text blocks for:
- Director's Report (`BoardsReportTextBlock`)
- Auditor's Report (`AuditorsReportTextBlock`) 
- Significant Accounting Policies (`DescriptionOfAccountingPoliciesAndMethods`)

Currently these are placeholders. Need DOCX parser to extract and format.

### 3. Limited Element Mappings
Only ~50 elements mapped in `element_mappings.json`. Real filings may need 200+ elements. Mappings need expansion based on actual taxonomy coverage.

### 4. No MCA Validation Tool Integration
Output should be validated against MCA's official XBRL validation tool before submission. This is a manual step currently.

### 5. Excel Template Completeness
The 8-sheet Excel template covers major areas but may need additional sheets/fields for comprehensive filings.

---

## Conversation History Context

### Previous Chat Sessions (Transcripts Available)
1. `2026-02-10-18-39-56-xbrl-xml-structure-analysis.txt` - Analyzed sample_xbrl.xml structure
2. `2026-02-11-01-50-06-generalized-xbrl-generator-design.txt` - Design planning
3. `2026-03-18-13-40-28-xbrl-generator-implementation.txt` - Full implementation session

### User Context (Lakshmanan)
- Developer at Indefine, Bangalore
- Building for finance organization client
- Has taxonomy files locally
- Familiar with MCA filings and Indian tax provisions
- Uses Next.js, Express, Prisma for web projects

---

## Immediate Next Steps (See TODO.md)

1. **Add XSD schema validation** - Integrate user's local taxonomy files
2. **Expand element mappings** - Add more XBRL elements from taxonomy
3. **Add DOCX parser** - Extract text blocks from audit/director reports
4. **Comprehensive unit tests** - `tests/test_generator.py` exists but needs population
5. **Test with real data** - Generate XBRL for actual company filing
6. **MCA tool validation** - Verify output against official validation tool

---

## Files to Review First in Claude Code

1. `generator.py` - Main orchestrator, understand the flow
2. `config/namespaces.py` - Critical namespace definitions  
3. `mappings/element_mappings.json` - See what's mapped, add more
4. `templates/sample_company_config.json` - Input structure
5. `validators/business_rules.py` - Validation logic

---

## Contact Points

For any taxonomy-related questions, the ICAI (Institute of Chartered Accountants of India) maintains the official taxonomy documentation. MCA portal has filing guidelines.
