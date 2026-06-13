"""
XBRL Generator CLI

Command-line interface for the XBRL Generator.
"""

import sys
import json
from pathlib import Path
from typing import Optional

try:
    import click
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
except ImportError:
    print("CLI dependencies not installed. Run: pip install click rich")
    sys.exit(1)

from .generator import XBRLGenerator, generate_xbrl
from .parsers.config_parser import save_config_template, ConfigParser
from .parsers.excel_parser import create_excel_template
from .mappers.element_mapper import save_default_mappings
from .mappers.dimension_mapper import save_default_dimension_mappings
from .validators.business_rules import Severity

console = Console()


@click.group()
@click.version_option(version="1.0.0")
def cli():
    """XBRL Generator - Create MCA-compliant XBRL instance documents."""
    pass


@cli.command()
@click.option(
    '--config', '-c',
    required=True,
    type=click.Path(exists=True),
    help='Path to company configuration JSON file'
)
@click.option(
    '--financial-data', '-f',
    required=True,
    type=click.Path(exists=True),
    help='Path to financial data Excel file'
)
@click.option(
    '--output', '-o',
    required=True,
    type=click.Path(),
    help='Output path for XBRL file'
)
@click.option(
    '--taxonomy', '-t',
    default=None,
    help='Taxonomy URL (uses default if not specified)'
)
@click.option(
    '--no-validate',
    is_flag=True,
    help='Skip validation'
)
@click.option(
    '--strict',
    is_flag=True,
    help='Fail on warnings'
)
def generate(config, financial_data, output, taxonomy, no_validate, strict):
    """Generate XBRL instance document from configuration and data files."""
    
    console.print(Panel.fit(
        "[bold blue]XBRL Generator[/bold blue]\n"
        f"Config: {config}\n"
        f"Data: {financial_data}\n"
        f"Output: {output}"
    ))
    
    try:
        # Create generator
        generator_kwargs = {"company_config": config}
        if taxonomy:
            generator_kwargs["taxonomy_url"] = taxonomy
        
        generator = XBRLGenerator(**generator_kwargs)
        
        console.print(f"✓ Loaded company config: [cyan]{generator.company.name}[/cyan]")
        
        # Load financial data
        generator.load_financial_data(financial_data)
        console.print(f"✓ Loaded financial data: {len(generator.financial_data)} sheets")
        
        # Generate
        result = generator.generate(
            output_path=output,
            validate_first=not no_validate,
            fail_on_warnings=strict
        )
        
        # Display results
        if result.success:
            console.print(f"\n[bold green]✓ XBRL generated successfully![/bold green]")
            console.print(f"  Output: [cyan]{result.output_path}[/cyan]")
            console.print(f"  Contexts: {result.context_count}")
            console.print(f"  Facts: {result.fact_count}")
            
            if result.warnings:
                console.print(f"\n[yellow]Warnings ({len(result.warnings)}):[/yellow]")
                for w in result.warnings[:5]:
                    console.print(f"  ⚠ {w.message}")
                if len(result.warnings) > 5:
                    console.print(f"  ... and {len(result.warnings) - 5} more")
        else:
            console.print(f"\n[bold red]✗ Generation failed![/bold red]")
            console.print(f"\n[red]Errors ({len(result.validation_errors)}):[/red]")
            for e in result.validation_errors:
                console.print(f"  ✗ [{e.code}] {e.message}")
            
            sys.exit(1)
            
    except Exception as e:
        console.print(f"\n[bold red]Error: {str(e)}[/bold red]")
        sys.exit(1)


@cli.command()
@click.option(
    '--input', '-i',
    required=True,
    type=click.Path(exists=True),
    help='Path to XBRL file or config+data to validate'
)
@click.option(
    '--strict',
    is_flag=True,
    help='Treat warnings as errors'
)
def validate(input, strict):
    """Validate an XBRL file or configuration."""
    
    console.print(f"Validating: [cyan]{input}[/cyan]")
    
    try:
        if input.endswith('.json'):
            # Validate configuration
            errors = ConfigParser.validate(input)
            if errors:
                console.print("\n[red]Configuration errors:[/red]")
                for e in errors:
                    console.print(f"  ✗ {e}")
                sys.exit(1)
            else:
                console.print("[green]✓ Configuration is valid[/green]")
        else:
            console.print("[yellow]XML validation not yet implemented[/yellow]")
            console.print("Use MCA's validation tool for full schema validation")
            
    except Exception as e:
        console.print(f"[red]Error: {str(e)}[/red]")
        sys.exit(1)


@cli.command()
@click.option(
    '--type', '-t',
    type=click.Choice(['config', 'excel', 'elements', 'dimensions', 'all']),
    default='all',
    help='Type of template to create'
)
@click.option(
    '--output', '-o',
    type=click.Path(),
    default='templates',
    help='Output directory for templates'
)
def template(type, output):
    """Create template files for XBRL generation."""
    
    output_dir = Path(output)
    output_dir.mkdir(parents=True, exist_ok=True)
    
    templates_created = []
    
    if type in ['config', 'all']:
        config_path = output_dir / "company_config_template.json"
        save_config_template(config_path, format="json")
        templates_created.append(f"Config template: {config_path}")
    
    if type in ['excel', 'all']:
        excel_path = output_dir / "financial_data_template.xlsx"
        create_excel_template(excel_path)
        templates_created.append(f"Excel template: {excel_path}")
    
    if type in ['elements', 'all']:
        elements_path = output_dir / "element_mappings.json"
        save_default_mappings(elements_path)
        templates_created.append(f"Element mappings: {elements_path}")
    
    if type in ['dimensions', 'all']:
        dims_path = output_dir / "dimension_mappings.json"
        save_default_dimension_mappings(dims_path)
        templates_created.append(f"Dimension mappings: {dims_path}")
    
    console.print("\n[bold green]Templates created:[/bold green]")
    for t in templates_created:
        console.print(f"  ✓ {t}")


@cli.command()
@click.option(
    '--config', '-c',
    required=True,
    type=click.Path(exists=True),
    help='Path to company configuration JSON file'
)
@click.option(
    '--financial-data', '-f',
    type=click.Path(exists=True),
    help='Path to financial data Excel file (optional)'
)
def info(config, financial_data):
    """Display information about configuration and data."""
    
    try:
        generator = XBRLGenerator(config)
        
        # Company info table
        table = Table(title="Company Information")
        table.add_column("Property", style="cyan")
        table.add_column("Value", style="green")
        
        table.add_row("Name", generator.company.name)
        table.add_row("CIN", generator.company.cin)
        table.add_row("Type", generator.company.company_type)
        table.add_row("ROC", generator.company.roc)
        table.add_row("Incorporated", str(generator.company.incorporation_date))
        table.add_row("Reporting Period", 
                      f"{generator.company.reporting_period.cy_start} to "
                      f"{generator.company.reporting_period.cy_end}")
        table.add_row("Directors", str(len(generator.company.directors)))
        table.add_row("Shareholders", str(len(generator.company.shareholders)))
        
        console.print(table)
        
        if financial_data:
            from .parsers.excel_parser import ExcelParser
            parser = ExcelParser(financial_data)
            
            data_table = Table(title="Financial Data Summary")
            data_table.add_column("Sheet", style="cyan")
            data_table.add_column("Rows", style="green")
            
            for sheet in parser.get_available_sheets():
                rows = parser.parse_standard_sheet(sheet)
                data_table.add_row(sheet, str(len(rows)))
            
            console.print(data_table)
            parser.close()
            
    except Exception as e:
        console.print(f"[red]Error: {str(e)}[/red]")
        sys.exit(1)


@cli.command()
@click.option(
    '--config', '-c',
    required=True,
    type=click.Path(exists=True),
    help='Path to company configuration JSON file'
)
@click.option(
    '--financial-data', '-f',
    type=click.Path(exists=True),
    help='Path to financial data Excel file'
)
def stats(config, financial_data):
    """Display generation statistics."""
    
    try:
        generator = XBRLGenerator(config)
        
        if financial_data:
            generator.load_financial_data(financial_data)
        
        generator.generate_contexts()
        generator.generate_company_facts()
        
        statistics = generator.get_statistics()
        
        table = Table(title="Generation Statistics")
        table.add_column("Metric", style="cyan")
        table.add_column("Value", style="green")
        
        table.add_row("Company", statistics["company"])
        table.add_row("CIN", statistics["cin"])
        table.add_row("Total Contexts", str(statistics["total_contexts"]))
        table.add_row("Dimensional Contexts", str(statistics["dimensional_contexts"]))
        table.add_row("Total Facts", str(statistics["total_facts"]))
        table.add_row("Total Units", str(statistics["total_units"]))
        
        console.print(table)
        
        if statistics["facts_by_namespace"]:
            ns_table = Table(title="Facts by Namespace")
            ns_table.add_column("Namespace", style="cyan")
            ns_table.add_column("Count", style="green")
            
            for ns, count in statistics["facts_by_namespace"].items():
                ns_table.add_row(ns, str(count))
            
            console.print(ns_table)
        
        period_table = Table(title="Facts by Period")
        period_table.add_column("Period", style="cyan")
        period_table.add_column("Count", style="green")
        
        for period, count in statistics["facts_by_period"].items():
            period_table.add_row(period, str(count))
        
        console.print(period_table)
        
    except Exception as e:
        console.print(f"[red]Error: {str(e)}[/red]")
        sys.exit(1)


def main():
    """Main entry point for CLI."""
    cli()


if __name__ == "__main__":
    main()
