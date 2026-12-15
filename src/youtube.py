from __future__ import annotations
from dataclasses import dataclass
from typing import Dict, List, Optional

import streamlit as st
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError


YOUTUBE_API_RETRIES = 5
REPORT_CURRENCY = "EUR"


@dataclass
class YoutubeConfig:
    content_owner: str
    on_behalf_of_content_owner: Optional[str] = None
    currency: str = REPORT_CURRENCY


def _build_credentials_from_secrets() -> Credentials:
    """
    Reads OAuth from:
      [youtube_oauth] client_id / client_secret / refresh_token / token_uri (optional)
    Does NOT pass scopes into Credentials() to avoid invalid_scope on refresh.
    """
    yto = st.secrets.get("youtube_oauth", {}) or {}
    yt = st.secrets.get("youtube", {}) or {}  # fallback if needed

    client_id = (yto.get("client_id") or yt.get("client_id") or "").strip()
    client_secret = (yto.get("client_secret") or yt.get("client_secret") or "").strip()
    refresh_token = (yto.get("refresh_token") or yt.get("refresh_token") or "").strip()
    token_uri = (yto.get("token_uri") or yt.get("token_uri") or "https://oauth2.googleapis.com/token").strip()

    if not client_id or not client_secret or not refresh_token:
        raise RuntimeError(
            "Missing OAuth secrets. Put client_id/client_secret/refresh_token in [youtube_oauth]."
        )

    # KEY FIX: no scopes passed here -> avoids invalid_scope on refresh
    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=token_uri,
        client_id=client_id,
        client_secret=client_secret,
    )

    creds.refresh(Request())
    return creds


def build_yta_service(cfg: YoutubeConfig):
    creds = _build_credentials_from_secrets()
    return build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)


def build_youtube_data_service():
    """Build a YouTube Data API v3 service (for channel titles etc.)."""
    creds = _build_credentials_from_secrets()
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def list_groups(yta, cfg: YoutubeConfig) -> List[Dict[str, str]]:
    kwargs = {"mine": True}
    if cfg.on_behalf_of_content_owner:
        kwargs["onBehalfOfContentOwner"] = cfg.on_behalf_of_content_owner

    resp = yta.groups().list(**kwargs).execute()
    items = resp.get("items", []) or []

    out: List[Dict[str, str]] = []
    for it in items:
        gid = it.get("id", "")
        title = (it.get("snippet", {}) or {}).get("title") or it.get("title") or gid
        out.append({"id": gid, "title": title})
    return out


def list_group_items(yta, cfg: YoutubeConfig, group_id: str) -> List[Dict[str, str]]:
    """
    List all items (channels) in a YouTube Analytics group.
    Returns list of dicts with 'channelId' key.
    Uses pagination to get all items.
    Tries without onBehalfOfContentOwner first (matches working pattern),
    falls back to including it if needed.
    """
    all_items: List[Dict[str, str]] = []
    page_token = None

    # Try without onBehalfOfContentOwner first
    while True:
        kwargs = {"groupId": group_id}
        if page_token:
            kwargs["pageToken"] = page_token

        try:
            resp = yta.groupItems().list(**kwargs).execute()
        except Exception:
            # If it fails, try with onBehalfOfContentOwner
            if cfg.on_behalf_of_content_owner:
                kwargs["onBehalfOfContentOwner"] = cfg.on_behalf_of_content_owner
                resp = yta.groupItems().list(**kwargs).execute()
            else:
                raise

        items = resp.get("items", []) or []

        for it in items:
            resource = it.get("resource", {}) or {}
            channel_id = resource.get("id", "")
            if channel_id:
                all_items.append({"channelId": channel_id})

        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    return all_items


def get_channel_titles(channel_ids: List[str]) -> Dict[str, str]:
    """
    Fetch channel titles from YouTube Data API v3 for a list of channel IDs.
    Returns dict: {channel_id: channel_title}
    Handles batching (max 50 per request).
    """
    yt_data = build_youtube_data_service()
    titles: Dict[str, str] = {}

    # YouTube Data API allows up to 50 IDs per request
    batch_size = 50
    for i in range(0, len(channel_ids), batch_size):
        batch = channel_ids[i : i + batch_size]
        ids_str = ",".join(batch)

        resp = yt_data.channels().list(
            part="snippet",
            id=ids_str,
            maxResults=batch_size,
        ).execute()

        for item in resp.get("items", []):
            cid = item.get("id", "")
            title = (item.get("snippet", {}) or {}).get("title", cid)
            titles[cid] = title

    return titles


def _query_revenue(
    yta, cfg: YoutubeConfig, *, currency: Optional[str] = None, **params
) -> dict:
    """Ask YouTube for EUR on every request. Omitting currency would default to USD."""
    for code in (cfg.currency, currency):
        if code and code.upper() != REPORT_CURRENCY:
            raise ValueError("CMS revenue reports only support EUR.")

    request = yta.reports().query(
        ids=f"contentOwner=={cfg.content_owner}",
        currency=REPORT_CURRENCY,
        **params,
    )
    return request.execute(num_retries=YOUTUBE_API_RETRIES)


def query_channel_revenue_for_month(
    yta,
    cfg: YoutubeConfig,
    year: int,
    month: int,
    group_id: str,
    country: Optional[str] = None,
) -> Dict[str, Dict[str, float]]:
    """Query the same EUR channel metrics for one complete calendar month."""
    import calendar
    import datetime as dt

    last_day = calendar.monthrange(year, month)[1]
    return query_channel_revenue_for_period(
        yta, cfg,
        start_date=dt.date(year, month, 1).isoformat(),
        end_date=dt.date(year, month, last_day).isoformat(),
        group_id=group_id,
        country=country,
    )


def query_channel_revenue_for_period(
    yta,
    cfg: YoutubeConfig,
    start_date: str,
    end_date: str,
    group_id: str,
    country: Optional[str] = None,
) -> Dict[str, Dict[str, float]]:
    """
    Query per-channel revenue aggregated over an arbitrary date range within a group.

    Args:
        start_date: ISO date string (YYYY-MM-DD), inclusive
        end_date:   ISO date string (YYYY-MM-DD), inclusive
        group_id:   YouTube channel group ID
        country:    Optional ISO country code to filter by (e.g. "US")

    Returns dict: {channel_id: {metric_name: value}}

    Metrics returned (normalized keys):
      - estimatedRevenue
      - estimatedAdRevenue
      - estimatedRedPartnerRevenue

    If YouTube rejects the metric combination, request Premium separately.
    All three amounts come from YouTube in EUR.
    """
    filters = [f"group=={group_id}"]
    if country:
        filters.append(f"country=={country}")

    def fetch_metrics(metrics: str) -> Dict[str, Dict[str, float]]:
        resp = _query_revenue(
            yta, cfg,
            startDate=start_date,
            endDate=end_date,
            metrics=metrics,
            dimensions="channel",
            filters=";".join(filters),
        )
        headers = [h["name"] for h in (resp.get("columnHeaders") or [])]
        return {
            str(row[0]): {
                name: float(value or 0.0)
                for name, value in zip(headers[1:], row[1:])
            }
            for row in (resp.get("rows") or [])
        }

    try:
        return fetch_metrics("estimatedRevenue,estimatedAdRevenue,estimatedRedPartnerRevenue")
    except HttpError as exc:
        if exc.resp.status != 400:
            raise

    # Obtain the actual Premium metric even when it cannot be queried with ads.
    result = fetch_metrics("estimatedRevenue,estimatedAdRevenue")
    premium = fetch_metrics("estimatedRedPartnerRevenue")
    for channel_id, metrics in premium.items():
        result.setdefault(channel_id, {}).update(metrics)
    return result


def query_monthly_estimated_revenue(
    yta,
    cfg: YoutubeConfig,
    startDate: str,
    endDate: str,
    group_id: str,
    country: Optional[str] = None,
    currency: Optional[str] = None,
) -> Dict[str, float]:
    """Get monthly group revenue in EUR, optionally filtered by country."""
    filters = [f"group=={group_id}"]
    if country:
        filters.append(f"country=={country}")
    return _monthly_revenue(yta, cfg, startDate, endDate, filters, currency)


def query_monthly_total_cms_revenue(
    yta,
    cfg: YoutubeConfig,
    startDate: str,
    endDate: str,
    country: Optional[str] = None,
    currency: Optional[str] = None,
) -> Dict[str, float]:
    """Get monthly owner revenue in EUR, optionally filtered by country."""
    filters = [f"country=={country}"] if country else []
    return _monthly_revenue(yta, cfg, startDate, endDate, filters, currency)


def _monthly_revenue(
    yta, cfg: YoutubeConfig, startDate: str, endDate: str, filters: List[str], currency: Optional[str]
) -> Dict[str, float]:
    params = {"filters": ";".join(filters)} if filters else {}
    resp = _query_revenue(
        yta, cfg,
        startDate=startDate,
        endDate=endDate,
        metrics="estimatedRevenue",
        dimensions="month",
        currency=currency,
        **params,
    )
    return {str(month): float(value or 0.0) for month, value in (resp.get("rows") or [])}
