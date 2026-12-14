import pandas as pd
import pytest

from app.schemas import MeltParams
from app.services.transformation_service import TransformationError, apply_logged_transformation, melt_dataframe


@pytest.fixture
def sample_df():
    return pd.DataFrame({"ID": [1, 2], "Name": ["Alice", "Bob"], "Math": [90, 80], "Science": [85, 88]})


def test_basic_melt(sample_df):
    params = MeltParams(id_vars=["ID", "Name"], value_vars=["Math", "Science"], var_name="Subject", value_name="Score")
    result = melt_dataframe(sample_df, params)

    assert len(result) == 4
    assert "Subject" in result.columns
    assert "Score" in result.columns


def test_melt_without_value_vars(sample_df):
    params = MeltParams(id_vars=["ID", "Name"], var_name="Category", value_name="Points")
    result = melt_dataframe(sample_df, params)

    assert len(result) == 4
    assert "Category" in result.columns
    assert "Points" in result.columns


def test_melt_overlap_raises(sample_df):
    params = MeltParams(id_vars=["ID"], value_vars=["ID", "Math"])

    with pytest.raises(TransformationError, match="cannot be both"):
        melt_dataframe(sample_df, params)


def test_melt_missing_column_raises(sample_df):
    params = MeltParams(id_vars=["MissingCol"], value_vars=["Math"])

    with pytest.raises(TransformationError, match="not found in dataset"):
        melt_dataframe(sample_df, params)


def test_melt_conflict_with_target_name_raises(sample_df):
    params = MeltParams(id_vars=["ID", "Math"], value_vars=["Science"], var_name="Math")

    with pytest.raises(TransformationError, match="conflicts with an id_var"):
        melt_dataframe(sample_df, params)


def test_melt_empty_value_vars_raises(sample_df):
    # An explicitly empty value_vars list silently wipes the dataset when
    # id_vars are given (0 rows) and melts every column when they are not,
    # while null melts all non-id columns as documented.
    params = MeltParams(id_vars=["ID", "Name"], value_vars=[])
    with pytest.raises(TransformationError, match="value_vars must not be empty"):
        melt_dataframe(sample_df, params)

    params = MeltParams(id_vars=[], value_vars=[])
    with pytest.raises(TransformationError, match="value_vars must not be empty"):
        melt_dataframe(sample_df, params)

    # Same guard applies to raw dict params.
    with pytest.raises(TransformationError, match="value_vars must not be empty"):
        melt_dataframe(sample_df, {"id_vars": ["ID"], "value_vars": []})


def test_melt_empty_value_vars_replay_reproduces_recorded_step(sample_df):
    # A step recorded before the empty-value_vars guard existed must still
    # replay to its saved result; only fresh submissions are rejected.
    details = {"melt_params": {"id_vars": ["ID", "Name"], "value_vars": []}}
    replayed = apply_logged_transformation(sample_df, "melt", details, replay=True)
    assert len(replayed) == 0
    assert replayed.columns.tolist() == ["ID", "Name", "variable", "value"]

    details = {"melt_params": {"id_vars": [], "value_vars": []}}
    replayed = apply_logged_transformation(sample_df, "melt", details, replay=True)
    assert len(replayed) == 8

    # Applying the same recorded step to new data keeps the guard on.
    with pytest.raises(TransformationError, match="value_vars must not be empty"):
        apply_logged_transformation(sample_df, "melt", details)


def test_melt_null_value_vars_still_melts_all_non_id_columns(sample_df):
    params = MeltParams(id_vars=["ID", "Name"], value_vars=None)
    result = melt_dataframe(sample_df, params)

    assert len(result) == 4
    assert result.columns.tolist() == ["ID", "Name", "variable", "value"]
