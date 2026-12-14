# DataLoom

> [!IMPORTANT]
> **DataLoom is moving to [TensorMap](https://github.com/c2siorg/tensormap).** We plan to bring DataLoom’s data preparation tools into TensorMap so you can clean and transform data, build models, and evaluate them in one place.
>
> During the transition, only repository collaborators can open new pull requests here. If you already have a pull request open, you don’t need to resubmit it. Issues and comments remain open.
>
> Thank you to everyone who helped build DataLoom, including our Google Summer of Code contributors and mentors.

[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)

A web-based GUI for data wrangling — manage and transform tabular datasets (CSV, TSV, JSON, XLS, XLSX, Parquet) through a graphical interface powered by pandas, without writing code.

## Supported File Formats

- CSV (.csv)
- TSV (.tsv)
- JSON (.json)
- XLS (.xls, read-only)
- XLSX (.xlsx)
- Parquet (.parquet)

## Features

- Upload and manage datasets in CSV, TSV, JSON, XLS, XLSX, and Parquet formats through a graphical interface
- Apply pandas-powered transformations: filter, sort, pivot, deduplicate, and more
- Inline cell editing and row/column management
- Checkpoint system — save and revert dataset states
- Compare a working dataset with saved checkpoints using positional or identifier-based row matching, with independent pagination for row and cell changes
- Full action history tracking via change logs

## Prerequisites

- Node.js >= 18
- Python 3.12+
- [uv](https://docs.astral.sh/uv/) (Python package manager)
- PostgreSQL

## Getting Started

### Backend

```bash
cd dataloom-backend
cp .env.example .env
uv sync
uv run uvicorn app.main:app --reload --port 4200
```

### Frontend

```bash
cd dataloom-frontend
npm install
npm run dev
```

| Service  | Port |
|----------|------|
| Frontend | 3200 |
| Backend  | 4200 |

## Running Tests

```bash
# Backend
cd dataloom-backend && uv run pytest

# Frontend
cd dataloom-frontend && npm run test
```

## Project Structure

```
dataloom/
  dataloom-backend/    # Python FastAPI server
  dataloom-frontend/   # React + Vite SPA
```

## Contributing

For new contributions, see [TensorMap’s contribution guide](https://github.com/c2siorg/tensormap/blob/main/CONTRIBUTING.md). If you’re working on an existing DataLoom pull request, follow the [DataLoom guidelines](CONTRIBUTING.md).

## License

[Apache 2.0](LICENSE)

## Author

[Oshan Mudannayake](mailto:oshan.ivantha@gmail.com)

For questions or queries about this project, please reach out via email.
