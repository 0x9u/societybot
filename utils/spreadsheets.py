import pandas as pd


def no_formula(v):
    """NOTE: text starting with = becomes a live excel formula and these cells can come from public forms.
    only = needs it, in xlsx stuff like +61 400 000 000 stays text and mustnt get an apostrophe"""
    return f"'{v}" if isinstance(v, str) and v.startswith("=") else v


def no_formulas(df: pd.DataFrame) -> pd.DataFrame:
    return df.map(no_formula)
