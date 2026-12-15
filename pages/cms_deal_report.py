import datetime as dt
import calendar
import io

import pandas as pd
import streamlit as st
from openpyxl import load_workbook
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter

from src.youtube import (
    REPORT_CURRENCY,
    YoutubeConfig,
    build_yta_service,
    list_group_items,
    get_channel_titles,
    query_channel_revenue_for_period,
)

st.set_page_config(page_title="CMS Deal Channel Report", layout="wide")

# Path to the template file (adjust if needed)
TEMPLATE_PATH = "template_raport_cms_deal.xlsx"


st.title(f"📋 CMS Deal – Channel Revenue Report ({REPORT_CURRENCY})")
st.caption(
    "YouTube Analytics reports both worldwide and US revenue in **EUR**. "
    "The Excel report calculates US tax and partner shares in euros."
)

# ----- Configuration -----
with st.expander("1) Configuration", expanded=True):
    default_owner = st.secrets.get("youtube", {}).get("content_owner", "")
    default_on_behalf = st.secrets.get("youtube", {}).get("on_behalf_of_content_owner", "")

    col1, col2 = st.columns(2)
    with col1:
        content_owner = st.text_input(
            "YouTube CMS Content Owner ID",
            value=default_owner,
            key="cms_deal_owner",
        )
    with col2:
        on_behalf = st.text_input(
            "onBehalfOfContentOwner",
            value=default_on_behalf,
            key="cms_deal_on_behalf",
        )

# ----- Group ID + Period -----
with st.expander("2) Group & Period Selection", expanded=True):
    group_id = st.text_input(
        "Channel Group ID",
        value="",
        help="Paste the group ID from studio.youtube.com/group/<GROUP_ID>/analytics",
        key="cms_deal_group_id",
    )

    now = dt.date.today()
    years = list(range(2015, now.year + 2))
    months = list(range(1, 13))

    st.markdown("**Start of period**")
    c1, c2 = st.columns(2)
    with c1:
        start_year = st.selectbox(
            "Start year", years,
            index=years.index(now.year),
            key="cms_deal_start_year",
        )
    with c2:
        start_month = st.selectbox(
            "Start month", months,
            index=now.month - 1,
            key="cms_deal_start_month",
        )

    st.markdown("**End of period**")
    c3, c4 = st.columns(2)
    with c3:
        end_year = st.selectbox(
            "End year", years,
            index=years.index(now.year),
            key="cms_deal_end_year",
        )
    with c4:
        end_month = st.selectbox(
            "End month", months,
            index=now.month - 1,
            key="cms_deal_end_month",
        )

    # Compute start and end dates
    start_date_obj = dt.date(start_year, start_month, 1)
    last_day = calendar.monthrange(end_year, end_month)[1]
    end_date_obj = dt.date(end_year, end_month, last_day)

    if end_date_obj < start_date_obj:
        st.error("End month must be the same as or after the start month.")
        period_valid = False
    else:
        period_valid = True
        num_months = (end_year - start_year) * 12 + (end_month - start_month) + 1
        st.info(
            f"📅 Period: **{start_date_obj.isoformat()}** → **{end_date_obj.isoformat()}** "
            f"({num_months} month{'s' if num_months != 1 else ''})"
        )

    # Partner percentage applied to column L (Gross HaHaHa Partner Revenue)
    partner_pct = st.number_input(
        "Partner percentage (column L)",
        min_value=0.0,
        max_value=100.0,
        value=float(st.secrets.get("cms_deals", {}).get("partner_pct", 13.0)),
        step=0.5,
        help="Percentage applied to K to compute column L (Gross HaHaHa Partner Revenue).",
        key="cms_deal_partner_pct",
    )

# ----- Run -----
with st.expander("3) Generate Report", expanded=True):
    run = st.button("🚀 Generate Channel Revenue Report", type="primary", key="cms_deal_run")

    if run:
        # Validate inputs
        if not content_owner.strip():
            st.error("Please provide the Content Owner ID.")
            st.stop()
        if not group_id.strip():
            st.error("Please provide a Channel Group ID.")
            st.stop()
        if not period_valid:
            st.error("Please fix the period selection before running.")
            st.stop()

        try:
            ycfg = YoutubeConfig(
                content_owner=content_owner.strip(),
                on_behalf_of_content_owner=on_behalf.strip() or None,
            )
            yta = build_yta_service(ycfg)

            status = st.empty()
            progress = st.progress(0.0)

            start_date_iso = start_date_obj.isoformat()
            end_date_iso = end_date_obj.isoformat()

            # Step 1: Get channel IDs from the group
            status.info("Fetching channels from group…")
            group_items = list_group_items(yta, ycfg, group_id.strip())
            channel_ids = [item["channelId"] for item in group_items]

            if not channel_ids:
                st.error("No channels found in this group.")
                st.stop()

            st.success(f"Found {len(channel_ids)} channels in group.")
            progress.progress(0.15)

            # Step 2: Get channel titles
            status.info("Fetching channel titles…")
            titles_map = get_channel_titles(channel_ids)
            progress.progress(0.30)

            # Step 3: Query total revenue (all countries) aggregated over the period
            status.info(f"Querying total revenue ({start_date_iso} → {end_date_iso})…")
            total_revenue = query_channel_revenue_for_period(
                yta, ycfg,
                start_date=start_date_iso,
                end_date=end_date_iso,
                group_id=group_id.strip(),
                country=None,
            )
            progress.progress(0.60)

            # Step 4: Query US-only revenue aggregated over the period
            status.info(f"Querying US-only revenue ({start_date_iso} → {end_date_iso})…")
            us_revenue = query_channel_revenue_for_period(
                yta, ycfg,
                start_date=start_date_iso,
                end_date=end_date_iso,
                group_id=group_id.strip(),
                country="US",
            )
            progress.progress(0.85)

            # Step 5: Build the data rows
            status.info("Building report…")
            rows_data = []
            for cid in channel_ids:
                title = titles_map.get(cid, cid)
                t = total_revenue.get(cid, {})
                u = us_revenue.get(cid, {})

                rows_data.append({
                    "Channel": cid,
                    "Channel title": title,
                    "Estimated partner revenue (EUR)": t.get("estimatedRevenue", 0.0),
                    "Estimated partner ad revenue (EUR)": t.get("estimatedAdRevenue", 0.0),
                    "YouTube Premium partner revenue (EUR)": t.get("estimatedRedPartnerRevenue", 0.0),
                    "Total US (EUR)": u.get("estimatedRevenue", 0.0),
                    "US Revenue Ad (EUR)": u.get("estimatedAdRevenue", 0.0),
                    "US Revenue Premium (EUR)": u.get("estimatedRedPartnerRevenue", 0.0),
                })

            df = pd.DataFrame(rows_data)

            # Sort by total revenue descending
            df = df.sort_values(
                "Estimated partner revenue (EUR)", ascending=False
            ).reset_index(drop=True)

            progress.progress(0.90)

            # Step 6: Write into XLSX template
            status.info("Writing XLSX with formulas…")

            wb = load_workbook(TEMPLATE_PATH)
            ws = wb.active

            # Row 2 holds the report totals.
            # Data starts at row 3
            DATA_START_ROW = 3
            num_channels = len(df)
            data_end_row = DATA_START_ROW + num_channels - 1

            # Discard unused template rows, including their old exchange-rate formulas.
            if ws.max_row > data_end_row:
                ws.delete_rows(data_end_row + 1, ws.max_row - data_end_row)

            # Use the same labels and column order in the preview and workbook.
            for col, label in enumerate(df.columns, start=1):
                ws.cell(1, col, label)
            ws["I1"] = "US Tax (EUR)"
            ws["J1"] = "Revenue after US tax (EUR)"
            ws["K1"] = "Net partner revenue (EUR)"
            ws["L1"] = "Gross HaHaHa Partner Revenue (EUR)"
            ws["M1"] = "Gross Partner Revenue (EUR)"

            # Override the template's currency formats, including column defaults
            # and any new rows beyond its original data range.
            eur_format = '"€"#,##0.00'
            ws.row_dimensions[1].height = 36
            for col in range(3, 14):
                dim = ws.column_dimensions[get_column_letter(col)]
                dim.number_format = eur_format
                dim.width = max(dim.width, 19)
                ws.cell(1, col).alignment = Alignment(wrap_text=True, vertical="center")
                ws.cell(1, col).number_format = "General"
                for r in range(2, data_end_row + 1):
                    ws.cell(r, col).number_format = eur_format

            for r, values in enumerate(df.itertuples(index=False, name=None), start=DATA_START_ROW):
                for col, value in enumerate(values, start=1):
                    ws.cell(r, col, value)

                # Write formulas for columns I–M
                ws.cell(row=r, column=9, value=f"=F{r}*0.1")        # I: US Tax
                ws.cell(row=r, column=10, value=f"=C{r}-I{r}")       # J: after US tax
                ws.cell(row=r, column=11, value=f"=J{r}")            # K: already in EUR
                ws.cell(row=r, column=12, value=f"=K{r}*{partner_pct}%")        # L: Gross HaHaHa Partner Revenue
                ws.cell(row=r, column=13, value=f"=K{r}-L{r}")       # M: Gross Partner Revenue

            # Sum the numeric columns and apply the same partner split to the totals.
            for col in range(3, 12):
                letter = get_column_letter(col)
                ws.cell(2, col, f"=SUM({letter}{DATA_START_ROW}:{letter}{data_end_row})")
            ws["L2"] = f"=K2*{partner_pct}%"
            ws["M2"] = "=K2-L2"

            # Save to BytesIO
            output_buf = io.BytesIO()
            wb.save(output_buf)
            output_buf.seek(0)
            xlsx_bytes = output_buf.getvalue()

            progress.progress(1.0)
            status.success(f"Done ✅ Report generated with {num_channels} channels.")

            # Display preview
            st.subheader("Preview")
            col1, col2, col3 = st.columns(3)
            with col1:
                st.metric("Channels", num_channels)
            with col2:
                total_rev = df["Estimated partner revenue (EUR)"].sum()
                st.metric("Total Revenue (EUR)", f"€{total_rev:,.2f}")
            with col3:
                total_us = df["Total US (EUR)"].sum()
                st.metric("Total US Revenue (EUR)", f"€{total_us:,.2f}")

            st.dataframe(df, use_container_width=True)

            # Download — filename reflects the period
            start_str = f"{start_year:04d}-{start_month:02d}"
            end_str = f"{end_year:04d}-{end_month:02d}"
            if start_str == end_str:
                period_str = start_str
            else:
                period_str = f"{start_str}_to_{end_str}"
            filename = f"cms_deal_report_{period_str}_{REPORT_CURRENCY}.xlsx"

            st.download_button(
                label="📥 Download XLSX Report",
                data=xlsx_bytes,
                file_name=filename,
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.spreadsheet",
            )

        except Exception as e:
            st.exception(e)
