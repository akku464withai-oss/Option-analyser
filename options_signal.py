"""CALL / PUT / NO TRADE analyser for indices and F&O stocks (Upstox).
Run:  pip install streamlit requests pandas
      streamlit run options_signal.py
An experiment to test ideas, not investment advice.
"""
import gzip
import json
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from urllib.parse import quote

import pandas as pd
import requests
import streamlit as st

INDICES = {"NIFTY": "NSE_INDEX|Nifty 50", "SENSEX": "BSE_INDEX|SENSEX",
           "BANKNIFTY": "NSE_INDEX|Nifty Bank"}
GOOD = "surge rally gain jump beat upgrade record growth rise soar profit cut-rates ceasefire".split()
BAD = "crash fall drop plunge miss downgrade war tariff loss slump selloff probe inflation".split()

st.set_page_config(page_title="Options Signal", layout="wide")
st.title("Options Signal Analyser")
token = st.sidebar.text_input("Upstox Analytics Token", type="password")
if not token:
    st.info("Paste your Upstox Analytics Token to start.")
    st.stop()


def get(url, **params):
    r = requests.get("https://api.upstox.com" + url, params=params, timeout=15, headers={
        "Accept": "application/json", "Authorization": f"Bearer {token}"})
    if r.status_code != 200:
        st.error(f"Upstox error {r.status_code}: {r.text[:200]}")
        st.stop()
    return r.json()["data"]


@st.cache_data(ttl=86400)
def symbols():
    out = dict(INDICES)
    url = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
    for i in json.loads(gzip.decompress(requests.get(url, timeout=60).content)):
        if i.get("segment") == "NSE_FO" and i.get("underlying_type") == "EQUITY":
            out[i["underlying_symbol"]] = i["underlying_key"]
    return out


all_symbols = symbols()
name = st.sidebar.selectbox("Index or stock", list(all_symbols))
key = all_symbols[name]
budget = st.sidebar.number_input("Most you can afford to lose on this trade (₹)", 0, value=2000, step=500)


def candles(path):
    rows = get(f"/v3/historical-candle/{path}")["candles"]
    df = pd.DataFrame([r[:5] for r in rows], columns=["time", "open", "high", "low", "close"])
    return df.sort_values("time").reset_index(drop=True)


def add_score(df):
    c = df.close
    fast, slow = c.ewm(span=9).mean(), c.ewm(span=21).mean()
    diff = c.diff()
    up = diff.clip(lower=0).ewm(alpha=1 / 14).mean()
    down = (-diff.clip(upper=0)).ewm(alpha=1 / 14).mean()
    rsi = 100 * up / (up + down)
    df["score"] = ((fast > slow).astype(int) - (fast < slow).astype(int)
                   + (rsi > 55).astype(int) - (rsi < 45).astype(int)
                   + (c > df.high.shift()).astype(int) - (c < df.low.shift()).astype(int))
    return df


@st.cache_data(ttl=600)
def news(query):
    url = f"https://news.google.com/rss/search?q={quote(query + ' when:1d')}&hl=en-IN&gl=IN&ceid=IN:en"
    try:
        root = ET.fromstring(requests.get(url, timeout=10).content)
    except (requests.RequestException, ET.ParseError):
        return []
    return [i.findtext("title") for i in root.iter("item")][:10]


today = date.today()
daily = add_score(candles(f"{quote(key)}/days/1/{today}/{today - timedelta(days=730)}"))
intra = candles(f"intraday/{quote(key)}/minutes/5")

tech = int(daily.score.iloc[-1])
session = 0
if not intra.empty:
    last, first = intra.close.iloc[-1], intra.open.iloc[0]
    session = int(last > first) - int(last < first)

headlines = news(f"{name} share market India") + news("global stock markets")
words = " ".join(headlines).lower().split()
tone = sum(w.startswith(tuple(GOOD)) for w in words) - sum(w.startswith(tuple(BAD)) for w in words)
news_score = (tone > 2) - (tone < -2)

total = tech + session + news_score
signal = "CALL" if total >= 3 else "PUT" if total <= -3 else "NO TRADE"
st.header(f"Signal: {signal}")
st.write(f"Trend {tech:+d} (of ±3), today's session {session:+d}, news {news_score:+d}")

# Test: did the trend score get the NEXT day's direction right?
past = daily.assign(move=daily.close.shift(-1) - daily.close).iloc[30:-1]
trades = past[past.score.abs() >= 2]
if len(trades):
    hit = ((trades.score > 0) == (trades.move > 0)).mean()
    st.metric("Past accuracy of trend signal (next day)", f"{hit:.0%}", f"{len(trades)} signals",
              delta_color="off")
    st.caption("Around 50% is a coin toss. Even above 50% can lose money on options "
               "(time decay, IV, charges). News and session scores are not tested.")

if signal != "NO TRADE":
    contracts = get("/v2/option/contract", instrument_key=key)
    expiries = sorted({c["expiry"] for c in contracts if c["expiry"] > str(today)})
    if expiries:
        lot = next(c["lot_size"] for c in contracts if c["expiry"] == expiries[0])
        chain = get("/v2/option/chain", instrument_key=key, expiry_date=expiries[0])
        if chain:
            row = min(chain, key=lambda d: abs(d["strike_price"] - d["underlying_spot_price"]))
            opt = row["call_options" if signal == "CALL" else "put_options"]
            cost = opt["market_data"]["ltp"] * lot
            st.write(f"At-the-money: **{name} {row['strike_price']:g} "
                     f"{'CE' if signal == 'CALL' else 'PE'}**, expiry {expiries[0]}, "
                     f"one lot costs ₹{cost:,.0f} (all of it can be lost).")
            if cost > budget:
                st.warning("That is more than your loss limit, so skip this trade.")

st.line_chart(daily.set_index("time").close.tail(120))
st.subheader("Latest headlines")
for h in headlines:
    st.write("•", h)
