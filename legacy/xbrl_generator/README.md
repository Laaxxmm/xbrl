# XBRL Generator for Indian MCA Filings

A Python framework for generating MCA-compliant XBRL instance documents for Indian companies using the C&I (Corporate and Industrial) Taxonomy 2016.

## Features

- **Configuration-driven**: All company data in JSON, financial data in Excel
- **160+ contexts**: Automatically generates base and dimensional contexts
- **Built-in validation**: Balance sheet equations, mandatory elements, business rules
- **MCA-compliant output**: Proper ICAI taxonomy namespaces and structure
- **Extensible mappings**: External JSON files for element/dimension configuration
- **CLI and API**: Use from command line or integrate into your Python application

## Installation

```bash
# Clone or extract the package
cd xbrl_generator

# Install dependencies
pip install -r requirements.txt

# Or install as a package
pip install -e .
```

### Dependencies
- `openpyxl>=3.0.0` - Excel file parsing
- `lxml>=4.0.0` - XML generation
- `PyYAML>=5.0` - YAML configuration support (optional)

## Quick Start

### 1. Prepare Company Configuration

Create a JSON file with company details:

```json
{
  "cin": "U51909KA2021PTC153732",
  "name": "YOUR COMPANY PRIVATE LIMITED",
  "registered_address": {
    "line1": "123 Business Park",
    "city": "Bengaluru",
    "state": "Karnataka",
    "pincode": "560001"
  },
  "incorporation_date": "2021-10-28",
  "roc": "ROC-BENGALURU",
  "reporting_period": {
    "cy_start": "2024-04-01",
    "cy_end": "2025-03-31",
    "py_start": "2023-04-01",
    "py_end": "2024-03-31"
  },
  "directors": [...],
  "auditor": {...},
  "shareholders": [...]
}
```

See `templates/sample_company_config.json` for a complete example.

### 2. Prepare Financial Data

Use the provided Excel template (`templates/financial_data_template.xlsx`) with sheets:
- **Balance_Sheet** - Assets, liabilities, equity
- **Profit_Loss** - Revenue, expenses, profit
- **Cash_Flow** - Operating, investing, financing activities
- **Fixed_Assets_PPE** - Asset class movements
- **Share_Capital** - Share class details
- **Notes_Details** - Dimensional breakdowns
- **Disclosures** - Text block content

### 3. Generate XBRL

#### Using CLI
```bash
python -m xbrl_generator generate \
    --config company_config.json \
    --financial-data financials.xlsx \
    --output output.xml
```

#### Using Python API
```python
from xbrl_generator import XBRLGenerator
from xbrl_generator.parsers import ConfigParser

# Load configuration
config = ConfigParser.parse("company_config.json")

# Initialize generator
generator = XBRLGenerator(config)

# Load financial data
generator.load_financial_data("financials.xlsx")

# Generate XBRL
result = generator.generate("output.xml")

if result.success:
    print(f"✓ Generated {result.fact_count} facts")
    print(f"✓ Created {result.context_count} contexts")
else:
    for error in result.validation_errors:
        print(f"✗ {error.severity}: {error.message}")
```

## CLI Commands

```bash
# Generate XBRL from config and data
python -m xbrl_generator generate --config config.json --financial-data data.xlsx --output out.xml

# Validate existing XBRL file
python -m xbrl_generator validate --input out.xml

# Create template files
python -m xbrl_generator template --type config --output config.json
python -m xbrl_generator template --type excel --output template.xlsx

# Show statistics for generated file
python -m xbrl_generator generate --config config.json --financial-data data.xlsx --stats
```

## Project Structure

```
xbrl_generator/
├── generator.py              # Main XBRLGenerator class
├── cli.py                    # Command-line interface
├── config/
│   └── namespaces.py         # ICAI Taxonomy 2016 namespaces
├── models/
│   ├── company.py            # CompanyConfig, Director, Auditor
│   ├── context.py            # XBRLContext, DimensionMember
│   ├── fact.py               # XBRLFact, TextBlockFact
│   └── unit.py               # XBRLUnit definitions
├── parsers/
│   ├── config_parser.py      # JSON/YAML config parser
│   └── excel_parser.py       # Excel financial data parser
├── mappers/
│   ├── element_mapper.py     # Description → XBRL element
│   └── dimension_mapper.py   # Dimensional context config
├── generators/
│   ├── context_generator.py  # Context generation (160+)
│   ├── fact_generator.py     # Fact generation
│   └── xml_builder.py        # Final XML assembly
├── validators/
│   └── business_rules.py     # Validation rules
├── mappings/
│   ├── element_mappings.json      # XBRL element mappings
│   ├── dimension_mappings.json    # Dimension configurations
│   └── mandatory_elements.json    # Required elements
└── templates/
    ├── sample_company_config.json
    └── financial_data_template.xlsx
```

## Validation Rules

The generator performs automatic validation:

### Balance Sheet Equations
- Total Assets = Shareholders' Funds + Total Liabilities
- Shareholders' Funds = Share Capital + Reserves
- Current Assets = Cash + Receivables + Inventory + Other Current

### Mandatory Elements
- Company identification (CIN, name, address)
- Reporting period dates
- Share capital disclosure
- Director information
- Auditor details

### Conditional Mandatory
- If Tangible Assets > 0 → Depreciation Expense required
- If Borrowings > 0 → Finance Costs required
- If Revenue > 0 → Cost of Sales or similar required

## Taxonomy Reference

This generator uses the **ICAI C&I Taxonomy 2016** with the following namespace prefixes:

| Prefix | Namespace |
|--------|-----------|
| `in-gaap` | `http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap` |
| `in-ca` | `http://www.icai.org/xbrl/taxonomy/2016-03-31/in-ca` |
| `in-ca-ent` | `http://www.icai.org/xbrl/taxonomy/2016-03-31/in-ca/in-ca-ent` |
| `in-ci-ent` | `http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap/in-ci-ent` |

Taxonomy schema: `http://www.mca.gov.in/XBRL/2016/07/26/Taxonomy/CnI/in-ci-ent-2016-03-31.xsd`

## Extending Element Mappings

Add new element mappings in `mappings/element_mappings.json`:

```json
{
  "element": "NewXBRLElement",
  "namespace": "in-gaap",
  "period_type": "instant",
  "unit": "INR",
  "balance": "debit",
  "patterns": ["new element", "alternate name", "description match"]
}
```

The `patterns` array supports fuzzy matching against Excel row descriptions.

## Dimensional Data

The generator supports multi-dimensional data for:

| Dimension | Axis | Example Members |
|-----------|------|-----------------|
| Share Capital | ClassesOfShareCapitalAxis | EquityShares1Member, PreferenceSharesMember |
| Borrowings | TimePeriodOfBorrowingsAxis | LongTermBorrowingsMember, ShortTermBorrowingsMember |
| Borrowings | ClassificationOfBorrowingsAxis | SecuredBorrowingsMember, UnsecuredBorrowingsMember |
| Fixed Assets | ClassificationOfTangibleAssetsAxis | LandMember, BuildingsMember, PlantAndMachineryMember |
| Directors | DirectorsAxis | Typed dimension (Director1, Director2...) |
| Auditors | AuditorsAxis | Typed dimension |

## Output Format

Generated XBRL follows this structure:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" ...>
  
  <!-- Schema Reference -->
  <link:schemaRef xlink:href="..." xlink:type="simple"/>
  
  <!-- Contexts (160+) -->
  <xbrli:context id="D_CY">...</xbrli:context>
  <xbrli:context id="I_CY">...</xbrli:context>
  <xbrli:context id="I_CY_EquityShares1Member">...</xbrli:context>
  
  <!-- Units -->
  <xbrli:unit id="INR">...</xbrli:unit>
  <xbrli:unit id="shares">...</xbrli:unit>
  
  <!-- Facts -->
  <in-gaap:TotalAssets contextRef="I_CY" unitRef="INR" decimals="0">1000000</in-gaap:TotalAssets>
  <in-ca:CorporateIdentificationNumber contextRef="D_CY">U51909KA2021PTC153732</in-ca:CorporateIdentificationNumber>
  
</xbrli:xbrl>
```

## MCA Validation

After generating XBRL:

1. Download MCA's official XBRL validation tool from MCA portal
2. Upload the generated `.xml` file
3. Fix any validation errors reported
4. Submit through MCA21 portal

## Troubleshooting

### Common Issues

**"Element not mapped" warnings**
- Add missing mappings to `mappings/element_mappings.json`
- Check Excel row description matches patterns

**Balance sheet doesn't balance**
- Verify totals in Excel match component sums
- Check for missing line items

**Context ID errors**
- Ensure reporting period dates are correct
- Check period format (YYYY-MM-DD)

**Missing mandatory elements**
- Fill all required fields in company config
- Ensure Excel has data for required line items

### Debug Mode

Run with verbose output:
```bash
python -m xbrl_generator generate --config config.json --financial-data data.xlsx --verbose
```

## Contributing

1. See `TODO.md` for pending tasks
2. See `HANDOFF.md` for architecture details
3. Add tests in `tests/` directory
4. Update mappings as needed

## License

Internal use. Contact maintainer for licensing details.

## Support

For issues with:
- **XBRL taxonomy questions**: Refer to ICAI XBRL portal
- **MCA filing issues**: Refer to MCA21 helpdesk
- **Generator bugs**: Create issue in repository

---

*Built for Indian MCA C&I Taxonomy 2016 compliance*
