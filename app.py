import re
import json
import feedparser
import pandas as pd
import streamlit as st
from datetime import datetime, timedelta, timezone
from dateutil import parser as dtparser
from urllib.parse import quote
from pathlib import Path

# =========================
# DEFAULTS
# =========================
DEFAULT_MEDIA_SITES = {
    "CNN Indonesia": "cnnindonesia.com",
    "detikcom": "detik.com",
    "Kompas.com": "kompas.com",
    "MetroTV": "metrotvnews.com",
    "SINDOnews": "sindonews.com",
    "Tempo": "tempo.co",
}

DEFAULT_QUERY = (
    '(bencana OR banjir OR "tanah longsor" OR gempa OR "cuaca ekstrem") '
    'AND (aceh OR "sumatera utara" OR sumut OR "sumatera barat" OR sumbar) '
    'AND (penanggulangan OR tanggap OR darurat OR evakuasi OR "proses pemulihan" '
    'OR rehabilitasi OR rekonstruksi)'
)

ID_TZ = timezone(timedelta(hours=7))

# opsional: persist media yang ditambah user ke file json (biar tidak hilang saat restart)
MEDIA_STORE = Path("media_sources.json")


# =========================
# HELPERS
# =========================
def load_media_sources() -> dict[str, str]:
    """Load media sources from json if exists, else defaults."""
    if MEDIA_STORE.exists():
        try:
            data = json.loads(MEDIA_STORE.read_text(encoding="utf-8"))
            if isinstance(data, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
                return {k: v.lower().strip() for k, v in data.items()}
        except Exception:
            pass
    return dict(DEFAULT_MEDIA_SITES)


def save_media_sources(media_sites: dict[str, str]) -> None:
    MEDIA_STORE.write_text(json.dumps(media_sites, ensure_ascii=False, indent=2), encoding="utf-8")


def normalize_domain(domain: str) -> str:
    d = (domain or "").strip().lower()
    d = re.sub(r"^https?://", "", d)
    d = d.split("/")[0]
    return d


def google_news_rss_for_site(site: str, query: str, days: int) -> str:
    # when:7d = berita 7 hari terakhir
    q = f"site:{site} {query} when:{days}d"
    return f"https://news.google.com/rss/search?q={quote(q)}&hl=id&gl=ID&ceid=ID:id"


def safe_parse_dt(entry) -> datetime | None:
    for attr in ("published", "updated"):
        if hasattr(entry, attr):
            try:
                dt = dtparser.parse(getattr(entry, attr))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(ID_TZ)
            except Exception:
                pass
    return None


@st.cache_data(ttl=60 * 30)  # cache 30 menit
def fetch_news(media_sites: dict[str, str], selected_media: list[str], query: str, days: int) -> pd.DataFrame:
    rows = []
    for media in selected_media:
        site = media_sites.get(media)
        if not site:
            continue

        rss_url = google_news_rss_for_site(site, query, days)
        d = feedparser.parse(rss_url)

        for e in d.entries:
            title = getattr(e, "title", "").strip()
            link = getattr(e, "link", "").strip()
            dt = safe_parse_dt(e)

            if not title or not link:
                continue

            rows.append({
                "tanggal": dt.strftime("%Y-%m-%d %H:%M") if dt else "",
                "datetime": dt,
                "media": media,
                "judul": title,
                "link": link,
            })

    df = pd.DataFrame(rows)
    if df.empty:
        return df

    # dedupe by link
    df = df.drop_duplicates(subset=["link"]).copy()

    # sort newest
    df["datetime_sort"] = df["datetime"].fillna(datetime(1970, 1, 1, tzinfo=ID_TZ))
    df = df.sort_values("datetime_sort", ascending=False).drop(columns=["datetime_sort"])

    return df


def title_filter_df(df: pd.DataFrame, text: str, use_regex: bool, case_sensitive: bool) -> pd.DataFrame:
    if not text:
        return df

    flags = 0 if case_sensitive else re.IGNORECASE

    if use_regex:
        try:
            pattern = re.compile(text, flags=flags)
            return df[df["judul"].apply(lambda x: bool(pattern.search(str(x))))].copy()
        except re.error:
            st.warning("Regex tidak valid. Matikan opsi regex atau perbaiki polanya.")
            return df
    else:
        return df[df["judul"].astype(str).str.contains(text, case=case_sensitive, na=False)].copy()


# =========================
# APP
# =========================
st.set_page_config(page_title="Monitoring Berita Bencana (Sumut–Aceh–Sumbar)", layout="wide")
st.title("Dashboard Monitoring Berita")

# session init
if "media_sites" not in st.session_state:
    st.session_state.media_sites = load_media_sources()

# =========================
# SIDEBAR: manajemen media + query
# =========================
with st.sidebar:
    st.header("Manajemen Media")

    with st.expander("Tambah media baru"):
        new_name = st.text_input("Nama media", placeholder="Contoh: ANTARA", key="new_name")
        new_domain = st.text_input("Domain media", placeholder="Contoh: antara.id", key="new_domain")
        if st.button("Tambah media", key="btn_add_media"):
            name = (new_name or "").strip()
            domain = normalize_domain(new_domain)
            if not name or not domain:
                st.error("Nama media dan domain wajib diisi.")
            else:
                st.session_state.media_sites[name] = domain
                save_media_sources(st.session_state.media_sites)  # persist
                st.success(f"Ditambahkan: {name} → {domain}")
                st.cache_data.clear()

    with st.expander("Hapus media"):
        to_remove = st.multiselect(
            "Pilih media untuk dihapus",
            options=list(st.session_state.media_sites.keys()),
            key="remove_media"
        )
        if st.button("Hapus yang dipilih", key="btn_remove_media"):
            for m in to_remove:
                st.session_state.media_sites.pop(m, None)
            save_media_sources(st.session_state.media_sites)  # persist
            st.success("Media terhapus.")
            st.cache_data.clear()

    st.divider()
    st.header("Pengaturan Pencarian")

    days = st.slider("Ambil berita (hari terakhir)", min_value=1, max_value=30, value=7, key="days")
    query = st.text_area("Query (Google News)", value=DEFAULT_QUERY, height=160, key="query")

    st.caption("Catatan: query ini dipakai dalam format Google News RSS dengan filter site:domain dan when:Xd.")


# =========================
# MAIN FILTER BAR (1 baris di atas tabel)
# =========================
st.subheader("Filter Utama")

c1, c2, c3, c4, c5 = st.columns([1.3, 1.3, 2.5, 2.6, 0.7])

with c1:
    start_date = st.date_input(
        "Mulai",
        value=(datetime.now(ID_TZ) - timedelta(days=7)).date(),
        key="start_date"
    )

with c2:
    end_date = st.date_input(
        "Sampai",
        value=datetime.now(ID_TZ).date(),
        key="end_date"
    )

with c3:
    selected_media = st.multiselect(
        "Media",
        options=list(st.session_state.media_sites.keys()),
        default=list(st.session_state.media_sites.keys()),
        key="selected_media"
    )

with c4:
    title_text = st.text_input(
        "Filter Judul",
        placeholder='Contoh: BNPB, rehabilitasi, "status darurat"',
        key="title_text"
    )
    opt1, opt2 = st.columns(2)
    with opt1:
        use_regex = st.checkbox("Regex", value=False, key="use_regex")
    with opt2:
        case_sensitive = st.checkbox("Case sensitive", value=False, key="case_sensitive")

with c5:
    st.write("")  # spacer
    refresh = st.button("🔄", key="refresh_btn")

if refresh:
    st.cache_data.clear()

# guard
if not selected_media:
    st.info("Pilih minimal 1 media.")
    st.stop()

# =========================
# FETCH & FILTER
# =========================
df = fetch_news(st.session_state.media_sites, selected_media, query, days)

if df.empty:
    st.info("Belum ada berita yang match filter saat ini.")
    st.stop()

# filter by date range
start_dt = datetime.combine(start_date, datetime.min.time(), tzinfo=ID_TZ)
end_dt = datetime.combine(end_date, datetime.max.time(), tzinfo=ID_TZ)

df2 = df.copy()
df2["datetime"] = df2["datetime"].fillna(datetime(1970, 1, 1, tzinfo=ID_TZ))
df2 = df2[(df2["datetime"] >= start_dt) & (df2["datetime"] <= end_dt)].copy()

# filter by title
df2 = title_filter_df(df2, title_text, use_regex, case_sensitive)

st.caption(f"Total berita: {len(df2)}")

# =========================
# TABLE (tanggal | media | judul | link)
# =========================
show = df2[["tanggal", "media", "judul", "link"]].copy()

st.data_editor(
    show,
    use_container_width=True,
    hide_index=True,
    disabled=True,  # biar tidak bisa diedit
    column_config={
        "link": st.column_config.LinkColumn(
            "link",
            display_text="Buka"
        )
    },
)