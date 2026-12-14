# Code Execution MCP Server

A sandboxed environment for executing shell commands and Python code with pre-installed scientific computing packages.


## Tools

### `code_exec`

Execute shell commands in a sandboxed bash environment.

**Parameters:**
| Name | Type | Default | Description |
|------|------|---------|-------------|
| `action` | `"help"` \| `"exec"` | `"exec"` | Action: 'help' for usage info, 'exec' to run code |
| `code` | string \| null | null | Shell command to execute (required for exec action) |

**Examples:**

```bash
# Run a simple command
code_exec(action="exec", code="echo 'Hello World'")

# Run Python with pre-installed packages
code_exec(action="exec", code="python -c 'import numpy as np; print(np.array([1,2,3]).mean())'")

# Get help
code_exec(action="help")
```

## Pre-installed Packages

The base environment includes the following packages, intended for use in LLM-generated scripts:

**Data Science & Analytics:**
- numpy, pandas, scipy, statsmodels
- matplotlib, seaborn, plotly
- scikit-learn, xgboost
- duckdb

**Document Processing:**
- reportlab, fpdf2, pypdf, pdfplumber, pypdfium2 (PDF)
- openpyxl (Spreadsheets)
- python-pptx (Presentations)
- python-docx (Documents)
- beautifulsoup4, html5lib (HTML parsing)
- requests (HTTP)

**System tools:**
- LibreOffice Writer/Calc/Impress (`soffice --headless --convert-to pdf file.docx`)
- poppler-utils (`pdftotext`, `pdftoppm`, ...)

`soffice` and `libreoffice` resolve to `sandbox_bin/soffice` for sandboxed commands. LibreOffice's stock launcher (`oosplash`) exits with "/proc not mounted" when it can't stat `/proc/version`, and the sandbox denies `/proc` on purpose, so the wrapper starts `soffice.bin` directly. Calling `/usr/bin/soffice` by absolute path still goes through the stock launcher and fails under the sandbox.

### Note on server infrastructure packages

All `pyproject.toml` dependencies — including server infrastructure packages — are mirrored during the build into `/usr/local/lib/code_execution`, and `build_sandbox_env()` puts that directory on `PYTHONPATH` for sandboxed commands. This means packages like `datadog-api-client`, `redis`, `asyncpg`, `litellm`, `fastmcp`, `httpx`, and `loguru` are technically importable in user scripts, even though they are not intended for that purpose. There is no import-level sandboxing; isolation is enforced at the filesystem level via LD_PRELOAD.

The mirror is deliberately **not** installed into system site-packages. When several services share one system interpreter, a mirror in `/usr/local/lib/python3*/dist-packages` shadows Debian's `/usr/lib/python3/dist-packages` for all of them. Anything that needs to reach model-run code must go through `CODE_EXEC_MIRROR`, never a site directory.

## Optional Dependency Modules

Additional specialized packages are uv dependency groups in `pyproject.toml`, added to the build with `--group <name>`:

### Finance Module

Enable financial analysis packages with `INSTALL_FINANCE=true`.

**Included packages:**
- numpy-financial (IRR, NPV, PMT)
- yfinance (Yahoo Finance data)
- pandas-datareader

**Use case:** Financial modeling, market data analysis, portfolio calculations.

### Data Science Extended Module

Enable additional data science packages with `INSTALL_DATA_SCIENCE=true`.

**Included packages:**
- PyPDF2 (legacy PDF library)
- mpmath (arbitrary precision math)

**Use case:** Advanced PDF processing, high-precision mathematical computation.

### Medicine Module

Enable medical imaging and DICOM support with `INSTALL_MEDICINE=true`.

**Included packages:**
- pydicom (DICOM file format)

**Use case:** Medical image analysis, DICOM file processing, radiology data workflows.

### Scientific Computing Module

Enable computational biology and physics with `INSTALL_SCICOMP=true`.

**Included packages:**
- biopython (biological computation, sequence analysis)
- openmm (molecular dynamics simulation)
- pyhmmer (HMMER sequence search)
- particle (particle physics data)

**Use case:** Bioinformatics, molecular modeling, computational chemistry, particle physics research.

### Configuration

`environment/Dockerfile` takes `INSTALL_MEDICINE` and `INSTALL_SCICOMP` build args:

```bash
docker build --build-arg INSTALL_SCICOMP=true ...
```

Other groups need their `--group <name>` added to the Dockerfile's `uv sync` and `uv export` lines.

All modules can be enabled together.
