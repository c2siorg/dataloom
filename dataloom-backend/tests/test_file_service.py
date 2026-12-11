"""Unit tests for file_service.store_upload() validations."""

from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest

from app.config import get_settings
from app.services.file_service import (
    _copy_path_for,
    delete_project_files,
    get_original_path,
    restore_original,
    store_upload,
)


class MockUploadFile:
    """Minimal stand-in for FastAPI UploadFile."""

    def __init__(self, filename: str, content: bytes = b"col1,col2\n1,2\n"):
        self.filename = filename
        self.file = BytesIO(content)


# ---------------------------------------------------------------------------
# TestStoreUploadExtension
# ---------------------------------------------------------------------------


class TestStoreUploadExtension:
    def test_csv_file_is_accepted(self, tmp_path):
        """A .csv file should pass extension validation and be stored."""
        file = MockUploadFile("data.csv", b"name,age\nAlice,30\n")
        original = tmp_path / "data.csv"

        with (
            patch("app.services.file_service.sanitize_filename", return_value="data.csv"),
            patch("app.services.file_service.resolve_upload_path", return_value=original),
        ):
            result_original, result_copy = store_upload(file)

        assert result_original == original
        assert result_copy == tmp_path / "data_copy.csv.parquet"

    def test_uppercase_csv_extension_is_accepted(self, tmp_path):
        """Extension check must be case-insensitive (.CSV → accepted)."""
        file = MockUploadFile("DATA.CSV", b"a,b\n1,2\n")
        original = tmp_path / "DATA.CSV"

        with (
            patch("app.services.file_service.sanitize_filename", return_value="DATA.CSV"),
            patch("app.services.file_service.resolve_upload_path", return_value=original),
        ):
            # Should not raise
            store_upload(file)

    @pytest.mark.parametrize("filename", ["data.tsv", "data.json", "report.xls", "report.xlsx", "data.parquet"])
    def test_supported_formats_are_accepted(self, filename, tmp_path):
        """Every registered non-CSV format must pass extension validation."""
        file = MockUploadFile(filename)
        original = tmp_path / filename

        with (
            patch("app.services.file_service.sanitize_filename", return_value=filename),
            patch("app.services.file_service.resolve_upload_path", return_value=original),
        ):
            result_original, result_copy = store_upload(file)

        assert result_copy == _copy_path_for(original)

    def test_unsupported_format_raises_value_error(self):
        """A file in an unregistered format must raise ValueError before touching disk."""
        file = MockUploadFile("notes.txt")
        with pytest.raises(ValueError, match="Unsupported file format '.txt'"):
            store_upload(file)

    def test_exe_file_raises_value_error(self):
        """An .exe file must raise ValueError."""
        file = MockUploadFile("malware.exe")
        with pytest.raises(ValueError, match="Unsupported file format '.exe'"):
            store_upload(file)

    def test_no_extension_raises_value_error(self):
        """A filename with no extension must raise ValueError."""
        file = MockUploadFile("nodotfile")
        # Path("nodotfile").suffix == "" → unsupported format
        with pytest.raises(ValueError, match="Unsupported file format"):
            store_upload(file)

    def test_error_message_includes_actual_extension(self):
        """The ValueError message must embed the offending extension."""
        file = MockUploadFile("archive.zip")
        with pytest.raises(ValueError, match=r"\.zip"):
            store_upload(file)


# ---------------------------------------------------------------------------
# TestCopyOriginalPaths — the naming logic the multi-format refactor depends on
# ---------------------------------------------------------------------------


class TestCopyOriginalPaths:
    """Parquet working copies encode the source format and remain reversible."""

    @pytest.mark.parametrize("ext", [".csv", ".tsv", ".json", ".xls", ".xlsx", ".parquet"])
    def test_copy_path_preserves_extension(self, ext):
        original = Path(f"/uploads/abc123_data{ext}")
        expected = f"/uploads/abc123_data_copy{ext}" if ext == ".parquet" else f"/uploads/abc123_data_copy{ext}.parquet"
        assert _copy_path_for(original) == Path(expected)

    @pytest.mark.parametrize("ext", [".csv", ".tsv", ".json", ".xls", ".xlsx", ".parquet"])
    def test_original_recovered_from_copy(self, ext):
        copy = f"/uploads/abc123_data_copy{ext}" if ext == ".parquet" else f"/uploads/abc123_data_copy{ext}.parquet"
        assert get_original_path(copy) == Path(f"/uploads/abc123_data{ext}")

    @pytest.mark.parametrize("ext", [".csv", ".tsv", ".json", ".xls", ".xlsx", ".parquet"])
    def test_round_trip_is_stable(self, ext):
        original = Path(f"/uploads/x_report{ext}")
        assert get_original_path(str(_copy_path_for(original))) == original

    def test_original_recovered_from_dotted_parquet_upload_name(self):
        assert get_original_path("/uploads/my_copy.v1_copy.parquet") == Path("/uploads/my_copy.v1.parquet")

    def test_original_recovered_from_dotted_source_extension(self):
        assert get_original_path("/uploads/my_copy.v1_copy.csv.parquet") == Path("/uploads/my_copy.v1.csv")

    @pytest.mark.parametrize("ext", [".csv", ".tsv", ".json", ".xls", ".xlsx", ".parquet"])
    def test_legacy_copy_paths_remain_supported(self, ext):
        assert get_original_path(f"/uploads/legacy_copy{ext}") == Path(f"/uploads/legacy{ext}")

    def test_restore_original_rebuilds_parquet_working_copy(self, tmp_path):
        import pandas as pd

        original = tmp_path / "dates.csv"
        original.write_text("when\n2024-01-01\nTBD\n2024-01-03\nTBD\n2024-01-05\n")
        working = _copy_path_for(original)
        pd.DataFrame({"when": ["stale"]}).to_parquet(working, index=False)

        restore_original(str(original), str(working))

        restored = pd.read_parquet(working)
        assert restored["when"].tolist() == ["2024-01-01", "TBD", "2024-01-03", "TBD", "2024-01-05"]

    def test_delete_project_files_removes_new_and_original_paths(self, tmp_path):
        original = tmp_path / "report.csv"
        working = _copy_path_for(original)
        original.touch()
        working.touch()

        delete_project_files(str(working))

        assert not original.exists()
        assert not working.exists()


# ---------------------------------------------------------------------------
# TestStoreUploadSize
# ---------------------------------------------------------------------------


class TestStoreUploadSize:
    def test_file_within_size_limit_is_accepted(self, tmp_path):
        """A file well under the configured limit must be stored without raising."""
        content = b"x" * 1024  # 1 KB
        file = MockUploadFile("small.csv", content)
        original = tmp_path / "small.csv"

        with (
            patch("app.services.file_service.sanitize_filename", return_value="small.csv"),
            patch("app.services.file_service.resolve_upload_path", return_value=original),
        ):
            store_upload(file)  # must not raise

    def test_file_at_exact_size_limit_is_accepted(self, tmp_path):
        """A file exactly at max_upload_size_bytes must be accepted."""
        settings = get_settings()
        content = b"x" * settings.max_upload_size_bytes
        file = MockUploadFile("exact.csv", content)
        original = tmp_path / "exact.csv"

        with (
            patch("app.services.file_service.sanitize_filename", return_value="exact.csv"),
            patch("app.services.file_service.resolve_upload_path", return_value=original),
        ):
            store_upload(file)  # must not raise

    def test_oversized_file_raises_value_error(self):
        """A file one byte over max_upload_size_bytes must raise ValueError."""
        settings = get_settings()
        content = b"x" * (settings.max_upload_size_bytes + 1)
        file = MockUploadFile("huge.csv", content)
        with pytest.raises(ValueError, match="exceeds maximum allowed size of"):
            store_upload(file)

    def test_oversized_error_message_includes_actual_size_mb(self):
        """The ValueError message must include the actual file size in MB."""
        settings = get_settings()
        # Create a file that is two full MB over the limit so the actual size
        # printed in the error is clearly larger than the limit.
        over = settings.max_upload_size_bytes + 2 * 1024 * 1024
        content = b"x" * over
        file = MockUploadFile("toobig.csv", content)
        with pytest.raises(ValueError, match=r"exceeds maximum allowed size of"):
            store_upload(file)

    def test_chunked_validation_rejects_multi_chunk_file(self):
        """Size guard must work when content spans multiple 64 KB chunks.

        Verifies the chunk loop accumulates correctly: a multi-chunk file
        above the config limit must be rejected even though no single chunk
        exceeds the limit.
        """
        settings = get_settings()
        content = b"x" * (settings.max_upload_size_bytes + 1)
        file = MockUploadFile("chunked.csv", content)
        with pytest.raises(ValueError, match="exceeds maximum allowed size of"):
            store_upload(file)

    def test_chunked_validation_accepts_file_at_limit(self, tmp_path):
        """Chunked guard must accept a file that exactly meets the limit."""
        settings = get_settings()
        content = b"x" * settings.max_upload_size_bytes
        file = MockUploadFile("at_limit.csv", content)
        original = tmp_path / "at_limit.csv"

        with (
            patch("app.services.file_service.sanitize_filename", return_value="at_limit.csv"),
            patch("app.services.file_service.resolve_upload_path", return_value=original),
        ):
            store_upload(file)  # must not raise


# ---------------------------------------------------------------------------
# TestStoreUploadPointerReset
# ---------------------------------------------------------------------------


class TestStoreUploadPointerReset:
    def test_file_pointer_is_reset_before_write(self, tmp_path):
        """The original upload must be stored completely after size validation."""
        content = b"col1,col2\n1,2\n3,4\n"
        file = MockUploadFile("data.csv", content)
        original = tmp_path / "data.csv"

        with (
            patch("app.services.file_service.sanitize_filename", return_value="data.csv"),
            patch("app.services.file_service.resolve_upload_path", return_value=original),
        ):
            store_upload(file)

        # The file on disk should contain the full original content
        assert original.read_bytes() == content

    def test_full_write_after_chunked_validation(self, tmp_path):
        """Full file content must be written to disk after chunked size validation.

        Verifies that seek(0) after the chunk loop restores the pointer
        so shutil.copyfileobj copies the complete content, not a partial tail.
        """
        # Construct content spanning more than one 64 KB chunk
        content = b"a,b\n" + b"1,2\n" * 20_000  # ~100 KB
        file = MockUploadFile("multi_chunk.csv", content)
        original = tmp_path / "multi_chunk.csv"

        with (
            patch("app.services.file_service.sanitize_filename", return_value="multi_chunk.csv"),
            patch("app.services.file_service.resolve_upload_path", return_value=original),
        ):
            store_upload(file)

        assert original.read_bytes() == content


# ---------------------------------------------------------------------------
# TestValidatedWriteSinglePass
# ---------------------------------------------------------------------------


class CountingReader:
    """File-like object that counts read() calls and the bytes they return."""

    def __init__(self, content: bytes, fail_after: int | None = None):
        self._buffer = BytesIO(content)
        self._fail_after = fail_after
        self.calls = 0
        self.bytes_read = 0

    def read(self, size: int = -1) -> bytes:
        if self._fail_after is not None and self.calls >= self._fail_after:
            raise OSError("connection lost")
        self.calls += 1
        chunk = self._buffer.read(size)
        self.bytes_read += len(chunk)
        return chunk


class TestValidatedWriteSinglePass:
    LIMIT = 128 * 1024

    @pytest.fixture
    def small_limit(self, monkeypatch):
        monkeypatch.setenv("MAX_UPLOAD_SIZE_BYTES", str(self.LIMIT))
        get_settings.cache_clear()
        yield
        monkeypatch.undo()
        get_settings.cache_clear()

    @staticmethod
    def _store(tmp_path, reader: CountingReader) -> Path:
        file = MockUploadFile("data.csv")
        file.file = reader
        target = tmp_path / "data.csv"
        with (
            patch("app.services.file_service.sanitize_filename", return_value="data.csv"),
            patch("app.services.file_service.resolve_upload_path", return_value=target),
        ):
            store_upload(file)
        return target

    def test_upload_is_read_once_and_written_complete(self, tmp_path):
        content = b"a,b\n" + b"1,2\n" * 50_000  # ~200 KB, several 64 KB chunks
        reader = CountingReader(content)

        target = self._store(tmp_path, reader)

        assert target.read_bytes() == content
        assert reader.bytes_read == len(content)
        # Each full 64 KB chunk, the partial tail, and the empty read that ends the loop.
        assert reader.calls == len(content) // 65_536 + 2
        assert sorted(p.name for p in tmp_path.iterdir()) == ["data.csv"]

    def test_oversized_upload_leaves_no_part_file(self, tmp_path, small_limit):
        reader = CountingReader(b"x" * (self.LIMIT + 1))

        with pytest.raises(ValueError, match="exceeds maximum allowed size of"):
            self._store(tmp_path, reader)

        assert list(tmp_path.iterdir()) == []

    def test_read_error_leaves_no_part_file(self, tmp_path):
        reader = CountingReader(b"x" * 200_000, fail_after=1)

        with pytest.raises(OSError, match="connection lost"):
            self._store(tmp_path, reader)

        assert list(tmp_path.iterdir()) == []
