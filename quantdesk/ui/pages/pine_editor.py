"""Pine Script Indicator Editor — write, validate, save, and preview custom Pine-style studies."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from quantdesk.strategy.pine.engine import evaluate_script, inspect_script, pine_indicator_dict
from quantdesk.strategy.pine.examples import example_names, get_example
from quantdesk.strategy.pine.store import delete_script, list_scripts, load_script, save_script
from quantdesk.ui.builder_helpers import make_synthetic_preview_df


_DEFAULT_SCRIPT = get_example("Dual EMA Cross")


def _ensure_state() -> None:
    st.session_state.setdefault("pine_editor_script", _DEFAULT_SCRIPT)
    st.session_state.setdefault("pine_editor_name", "MyPineIndicator")
    st.session_state.setdefault("indicators", [])


def _render_inspection(info) -> None:
    if not info.ok:
        for err in info.errors:
            st.error(err)
        return
    st.success("Script parsed successfully.")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Title", info.title or "—")
    c2.metric("Overlay", "Price chart" if info.overlay else "Lower panel")
    c3.metric("Inputs", str(len(info.inputs)))
    c4.metric("Outputs", str(len(info.outputs)))
    if info.inputs:
        st.markdown("**Detected inputs**")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Key": spec["key"],
                        "Kind": spec["kind"],
                        "Title": spec["title"],
                        "Default": "" if spec["defval"] is None else str(spec["defval"]),
                        "Min": "" if spec["minval"] is None else str(spec["minval"]),
                        "Max": "" if spec["maxval"] is None else str(spec["maxval"]),
                    }
                    for spec in info.inputs
                ]
            ),
            width="stretch",
            hide_index=True,
        )
    if info.outputs:
        st.markdown("**Detected output series**")
        st.dataframe(
            pd.DataFrame(
                [{"Title": o["title"], "Kind": o["kind"], "Line": o["line"]} for o in info.outputs]
            ),
            width="stretch",
            hide_index=True,
        )


def render(ctx) -> None:
    st.header("📜 Pine Script Indicator Editor")
    st.markdown(
        "Write or paste a **Pine Script v5/v6-style** indicator, validate it live, save it locally, "
        "and add it to the Strategy Builder. Scripts stay in the gitignored `pine_scripts/` folder."
    )
    _ensure_state()
    flash = st.session_state.pop("pine_save_flash", None)
    if flash:
        st.success(flash)

    left, right = st.columns([1.4, 1])
    with left:
        ex_col, load_col = st.columns(2)
        with ex_col:
            example = st.selectbox(
                "Built-in examples",
                ["(keep current script)"] + example_names(),
                key="pine_example_pick",
            )
            if st.button("Load example", width="stretch") and example != "(keep current script)":
                loaded = get_example(example)
                st.session_state["pine_editor_script"] = loaded
                st.session_state["pine_editor_textarea"] = loaded
                st.session_state["pine_editor_name"] = example.replace(" ", "")
                st.rerun()
        with load_col:
            saved = list_scripts()
            pick = st.selectbox("Saved local scripts", ["(none)"] + saved, key="pine_saved_pick")
            b1, b2 = st.columns(2)
            if b1.button("Load saved", width="stretch") and pick != "(none)":
                data = load_script(pick)
                loaded = data.get("script", "")
                st.session_state["pine_editor_script"] = loaded
                st.session_state["pine_editor_textarea"] = loaded
                st.session_state["pine_editor_name"] = data.get("name", pick)
                st.rerun()
            if b2.button("Delete saved", width="stretch") and pick != "(none)":
                delete_script(pick)
                st.success(f"Deleted {pick}")
                st.rerun()

        script = st.text_area(
            "Pine Script source",
            value=st.session_state.get("pine_editor_script", _DEFAULT_SCRIPT),
            height=420,
            key="pine_editor_textarea",
            help="Supports //@version=5/6, indicator(), input.*, ta.*, math.*, var/:=, if/else, and => helpers.",
        )
        st.session_state["pine_editor_script"] = script

        name = st.text_input("Save as", value=st.session_state.get("pine_editor_name", "MyPineIndicator"))
        st.session_state["pine_editor_name"] = name
        s1, s2 = st.columns(2)
        if s1.button("💾 Save script locally", type="primary", width="stretch"):
            try:
                saved_name = save_script(name, script)
                st.session_state["pine_save_flash"] = f"Saved `{saved_name}` under pine_scripts/ (gitignored)."
                st.session_state["pine_saved_pick"] = saved_name
                st.rerun()
            except Exception as e:  # noqa: BLE001
                st.error(f"Could not save: {e}")
        if s2.button("➕ Add to Strategy Builder", width="stretch"):
            try:
                ind = pine_indicator_dict(name or "Pine_1", script)
                existing = st.session_state.get("indicators", [])
                names = {x.get("name") for x in existing}
                if ind["name"] in names:
                    st.error("An indicator with that name already exists in the Strategy Builder.")
                else:
                    existing = existing.copy()
                    existing.append(ind)
                    st.session_state["indicators"] = existing
                    st.success(
                        f"Added **{ind['name']}** to Strategy Builder with outputs: "
                        + ", ".join(ind.get("output_columns") or [ind["name"]])
                    )
            except Exception as e:  # noqa: BLE001
                st.error(f"Could not add indicator: {e}")

    with right:
        st.subheader("Live validation")
        info = inspect_script(script)
        _render_inspection(info)
        st.caption(
            "Visual-only calls (`hline`, `bgcolor`, colors, linewidth) are ignored and never fail validation."
        )
        if info.ok and st.button("Preview outputs on sample data", width="stretch"):
            try:
                df = make_synthetic_preview_df(240)
                result = evaluate_script(script, df)
                preview = pd.DataFrame({title: result.outputs[title] for title in result.output_order})
                preview.index = df.index
                st.line_chart(preview)
                st.dataframe(preview.tail(12), width="stretch")
            except Exception as e:  # noqa: BLE001
                st.error(f"Preview failed: {e}")
