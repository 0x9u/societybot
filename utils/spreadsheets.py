import pandas as pd


def no_formula(v):
    """Text starting with = is saved as a live Excel formula, and these cells can come from public forms.
    Only = needs it: in an xlsx, text like +61 400 000 000 stays text and must not gain an apostrophe."""
    return f"'{v}" if isinstance(v, str) and v.startswith("=") else v


def no_formulas(df: pd.DataFrame) -> pd.DataFrame:
    return df.map(no_formula)
