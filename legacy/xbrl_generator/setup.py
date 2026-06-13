"""
XBRL Generator Setup

Install with: pip install -e .
"""

from setuptools import setup, find_packages

with open("README.md", "r", encoding="utf-8") as f:
    long_description = f.read()

setup(
    name="xbrl-generator",
    version="1.0.0",
    author="XBRL Generator Team",
    description="A comprehensive XBRL generator for Indian C&I Taxonomy 2016",
    long_description=long_description,
    long_description_content_type="text/markdown",
    url="https://github.com/example/xbrl-generator",
    packages=find_packages(exclude=["tests*"]),
    include_package_data=True,
    python_requires=">=3.8",
    install_requires=[
        "lxml>=4.9.0",
        "openpyxl>=3.1.0",
        "pandas>=2.0.0",
        "python-docx>=0.8.11",
        "pyyaml>=6.0",
        "pydantic>=2.0.0",
        "python-dateutil>=2.8.0",
        "click>=8.1.0",
        "rich>=13.0.0",
        "jsonschema>=4.17.0",
    ],
    extras_require={
        "dev": [
            "pytest>=7.0.0",
            "pytest-cov>=4.0.0",
            "mypy>=1.0.0",
        ]
    },
    entry_points={
        "console_scripts": [
            "xbrl-generator=xbrl_generator.cli:main",
        ]
    },
    classifiers=[
        "Development Status :: 4 - Beta",
        "Intended Audience :: Developers",
        "Intended Audience :: Financial and Insurance Industry",
        "License :: OSI Approved :: MIT License",
        "Operating System :: OS Independent",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.8",
        "Programming Language :: Python :: 3.9",
        "Programming Language :: Python :: 3.10",
        "Programming Language :: Python :: 3.11",
        "Topic :: Office/Business :: Financial :: Accounting",
        "Topic :: Text Processing :: Markup :: XML",
    ],
    keywords="xbrl mca india taxonomy financial reporting",
)
