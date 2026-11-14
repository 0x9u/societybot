import pandas as pd


def no_formula(v):
    """NOTE: text starting with = becomes a live excel formula and these cells can come from public forms.
    only = needs it, in xlsx stuff like +61 400 000 000 stays text and mustnt get an apostrophe"""
    return f"'{v}" if isinstance(v, str) and v.startswith("=") else v


def no_formulas(df: pd.DataFrame) -> pd.DataFrame:
    return df.map(no_formula)


def fit_columns(ws, number_formats: dict[str, str] | None = None):
    # widen to fit (narrow date cols show as #####), w/ an optional format per header
    for col in ws.iter_cols():
        ws.column_dimensions[col[0].column_letter].width = max(len(str(c.value)) for c in col if c.value is not None) + 4
        if fmt := (number_formats or {}).get(col[0].value):
            for cell in col[1:]:
                cell.number_format = fmt
