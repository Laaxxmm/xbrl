# XBRL Generator - TODO List

## Priority Legend
- 🔴 **P0** - Critical for production use
- 🟠 **P1** - Important for completeness
- 🟡 **P2** - Nice to have
- 🟢 **P3** - Future enhancements

---

## 🔴 P0 - Critical (Must Have for Production)

### [ ] XSD Schema Validation
Add validation against official MCA taxonomy XSD files.
- User has taxonomy files at `/Users/lakshmanan/Downloads/XBRL-All/XML generator/taxonomy`
- Implement using `lxml.etree.XMLSchema`
- Add CLI flag `--validate-schema`
- Location: Create `validators/schema_validator.py`

### [ ] Expand Element Mappings
Current: ~50 elements mapped in `mappings/element_mappings.json`
Needed: 200+ elements for comprehensive coverage
- Extract full element list from taxonomy XSD
- Add mappings for all balance sheet line items
- Add mappings for all P&L line items
- Add mappings for cash flow statement items
- Add mappings for disclosure notes

### [ ] Test with Real Company Data
- Get actual financial statements (use Syed Modern Rice Mills data if available)
- Generate complete XBRL filing
- Identify missing elements/mappings
- Fix any structural issues

### [ ] MCA Validation Tool Testing
- Download MCA's official XBRL validation tool
- Run generated output through validator
- Fix any compliance issues
- Document validation process

---

## 🟠 P1 - Important (Complete Feature Set)

### [ ] DOCX Parser for Text Blocks
XBRL requires text blocks for narrative content:
```
- BoardsReportTextBlock (Director's Report)
- AuditorsReportTextBlock (Auditor's Report)  
- DescriptionOfAccountingPoliciesAndMethods
- NotesToFinancialStatementsTextBlock
```
- Create `parsers/docx_parser.py` using `python-docx`
- Extract formatted text from Word documents
- Convert to XBRL-compliant HTML/text content
- Handle tables, lists, formatting

### [ ] Comprehensive Unit Tests
`tests/test_generator.py` exists but is mostly empty.
Add tests for:
- [ ] ConfigParser - valid/invalid JSON parsing
- [ ] ExcelParser - various Excel formats
- [ ] ElementMapper - fuzzy matching accuracy
- [ ] ContextGenerator - correct context IDs
- [ ] FactGenerator - proper fact creation
- [ ] XMLBuilder - valid XML output
- [ ] BusinessRulesValidator - all validation rules
- [ ] End-to-end generation test

### [ ] Dimension Mapping Completeness
Current dimensional contexts cover:
- ✅ Share capital (equity/preference shares)
- ✅ Borrowings (secured/unsecured, term loans/banks)
- ✅ Fixed assets (tangible asset classes)
- ✅ Directors, auditors, shareholders (typed)

Add missing dimensions:
- [ ] Investment property breakdown
- [ ] Intangible assets by class
- [ ] Financial instruments by category
- [ ] Segment reporting dimensions
- [ ] Geographic segments

### [ ] Excel Template Enhancement
Current template has 8 sheets. Add:
- [ ] Related party transactions sheet
- [ ] Segment information sheet
- [ ] Contingent liabilities sheet
- [ ] CSR expenditure sheet (if applicable)
- [ ] Employee benefits sheet
- [ ] Deferred tax schedule sheet

---

## 🟡 P2 - Nice to Have (Polish & Usability)

### [ ] GUI Interface
Build a simple web/desktop GUI:
- File upload for config JSON and Excel
- Preview generated XBRL
- Download button for output
- Validation results display
- Could use Streamlit or PyQt

### [ ] Auto-mapping Suggestions
When element mapping fails, suggest likely mappings:
- Use Levenshtein distance for fuzzy matching
- Present top 3 candidates to user
- Allow manual override
- Learn from user selections

### [ ] Incremental Generation
For large files, generate incrementally:
- Save intermediate state
- Resume from checkpoint
- Progress reporting

### [ ] Multiple Taxonomy Support
Currently hardcoded to C&I Taxonomy 2016.
Add support for:
- [ ] Banking taxonomy
- [ ] Insurance taxonomy
- [ ] NBFC taxonomy
- [ ] Updated 2024 taxonomy (when released)

### [ ] Validation Report Generation
Create detailed HTML/PDF validation report:
- List of all validations performed
- Pass/fail status for each
- Suggestions for fixing errors
- Summary statistics

### [ ] Batch Processing
Generate XBRL for multiple companies:
- Accept folder of config files
- Parallel processing
- Consolidated report
- Error handling per company

---

## 🟢 P3 - Future Enhancements

### [ ] Cloud Deployment
- Docker containerization
- AWS Lambda / Google Cloud Function
- REST API endpoint
- Authentication & rate limiting

### [ ] Integration APIs
- QuickBooks/Tally import
- Zoho Books integration  
- SAP export format
- Direct MCA submission (if API available)

### [ ] Audit Trail
- Log all generation attempts
- Version control for outputs
- Diff between versions
- Rollback capability

### [ ] ML-based Element Mapping
- Train model on successful mappings
- Auto-suggest element mappings
- Confidence scoring
- Continuous learning from corrections

### [ ] Multi-language Support
- UI localization
- Error messages in Hindi
- Documentation translation

---

## Bugs / Issues to Fix

### [ ] Empty Pycache Cleanup
The zip includes `__pycache__` directories. Add to .gitignore and clean before packaging.

### [ ] Error Handling Improvements
- Better error messages for malformed Excel
- Graceful handling of missing optional fields
- Clearer validation error descriptions

### [ ] Performance Optimization
For large filings (1000+ facts):
- Lazy loading of mappings
- Streaming XML generation
- Memory optimization

---

## Documentation Needed

### [ ] User Guide
Step-by-step guide for non-technical users:
- Installing dependencies
- Filling the Excel template
- Creating company config
- Running the generator
- Interpreting validation errors

### [ ] API Documentation
- Full docstrings for all public methods
- Example code snippets
- Return type documentation
- Exception documentation

### [ ] Taxonomy Reference
- List of all supported elements
- Required vs optional elements
- Dimension axis/member explanations
- Common filing patterns

---

## Testing Checklist for Release

- [ ] Unit tests passing
- [ ] Integration tests passing  
- [ ] Generated output validates against MCA tool
- [ ] Sample company generates without errors
- [ ] CLI commands work correctly
- [ ] Python API works as documented
- [ ] README is accurate and complete
- [ ] Dependencies locked in requirements.txt

---

## Notes

### Known Working Configuration
- Python 3.11+
- openpyxl 3.1.5
- lxml 6.0.2
- Tested on Ubuntu (Claude environment)

### Reference Files
- Sample XBRL: `/mnt/user-data/outputs/sample_xbrl.xml` (470KB, real filing)
- Generated sample: `/mnt/user-data/outputs/sample_xbrl_output.xml` (96KB)
- Excel template: `/mnt/user-data/outputs/financial_data_template.xlsx`

### User's Local Resources
- Taxonomy XSD files: `/Users/lakshmanan/Downloads/XBRL-All/XML generator/taxonomy`
