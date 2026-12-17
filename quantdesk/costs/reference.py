"""Dated lot size, expiry weekday and strike step for Indian index derivatives.

Public functions
----------------
``lot_size(symbol, on, expiry=None) -> int``
    ``symbol`` is NIFTY, BANKNIFTY, FINNIFTY, SENSEX or BANKEX (see ``SYMBOLS``;
    a few aliases such as ``"Nifty 50"`` and ``"Nifty Bank"`` are accepted).
    ``on`` is the trade date. ``expiry`` is the contract expiry. When ``expiry``
    is omitted, ``on`` is used as the expiry as well: the lot of the contract
    that expires on that date. Returns the lot size in units. Raises ``ValueError``
    for an unknown symbol or a date that cannot be read, and ``LookupError`` when
    no row covers that trade date and expiry.

``expiry_weekday(symbol, on, series="weekly") -> str | None``
    ``symbol`` as above. ``on`` is any date in the rule's period, including the
    expiry date. The tables are keyed by expiry date, not by the trade date on
    which a contract was listed. ``series`` is ``"weekly"`` or ``"monthly"``.
    Returns ``"Monday"``, ``"Tuesday"``, ``"Wednesday"``, ``"Thursday"`` or
    ``"Friday"``, or ``None`` when that series is not listed (BANKNIFTY weekly
    after 2024-11-13, for example). A trading-holiday shift to the previous
    session is not applied. Raises ``ValueError`` or ``LookupError`` as above.

``strike_step(symbol, on) -> int``
    ``symbol`` as above. ``on`` is the trade date. Returns the near-the-money
    strike interval in index points. Further-from-the-money and long-dated
    intervals are not in this table. Raises ``ValueError`` or ``LookupError``.

``normalize_symbol(symbol) -> str``
    Canonical name among ``SYMBOLS``, or ``ValueError``.

``reference_source(table, symbol, on, expiry=None, series="weekly") -> dict``
    ``table`` is ``"lot_size"``, ``"expiry_weekday"`` or ``"strike_step"``.
    The other arguments are the ones the matching function takes. Returns
    ``value``, ``source`` (the OpenAlgo citation), ``status`` (``"verified"``
    only where this change read a circular or notice that covers that lookup;
    otherwise ``"unverified"``), ``openalgo_status`` (the status OpenAlgo 2.4.1
    recorded, which is not the same check), ``checked_against`` (the document
    read for a verified lookup, else ``""``), ``note``, ``symbol`` and
    ``exchange``.

Attribution
-----------
The rows below are adapted from the OpenAlgo Python SDK 2.4.1 reference tables
``openalgo.backtest.reference.data`` (``lot_sizes.csv``, ``expiry_rules.csv``,
``strike_steps.csv``), limited to NIFTY, BANKNIFTY, FINNIFTY, SENSEX and BANKEX.
That package is MIT licensed:

    MIT License

    Copyright (c) 2024-2026 Rajandran R

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.

QuantDesk itself stays under AGPL-3.0-or-later. This notice covers the embedded
tables. ``status`` in :func:`reference_source` is this module's own check, not
OpenAlgo's. A figure whose circular was not read for this change is
``"unverified"`` even when ``openalgo_status`` is ``"verified"``. The OpenAlgo
source string is always kept. Notes on which lookups were read against NSE and
BSE circulars are in ``docs/bse-charges-and-reference.md``.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

__all__ = [
    "SYMBOLS",
    "lot_size",
    "expiry_weekday",
    "strike_step",
    "normalize_symbol",
    "reference_source",
]

SYMBOLS = ("NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX", "BANKEX")

_SYMBOL_ALIASES = {
    "NIFTY": "NIFTY",
    "NIFTY50": "NIFTY",
    "NIFTY 50": "NIFTY",
    "BANKNIFTY": "BANKNIFTY",
    "BANK NIFTY": "BANKNIFTY",
    "NIFTY BANK": "BANKNIFTY",
    "NIFTYBANK": "BANKNIFTY",
    "FINNIFTY": "FINNIFTY",
    "FIN NIFTY": "FINNIFTY",
    "NIFTY FIN SERVICE": "FINNIFTY",
    "NIFTY FINANCIAL SERVICES": "FINNIFTY",
    "SENSEX": "SENSEX",
    "BSE SENSEX": "SENSEX",
    "BANKEX": "BANKEX",
    "BSE BANKEX": "BANKEX",
}

_WEEKDAYS = {
    "MON": "Monday",
    "TUE": "Tuesday",
    "WED": "Wednesday",
    "THU": "Thursday",
    "FRI": "Friday",
    "NONE": None,
}

# (symbol, exchange, valid_from, valid_to, expiry_from, expiry_to, lot_size, source, openalgo_status, note)
_LOT_ROWS = (
    ('NIFTY', 'NFO', '2019-01-01', '2021-07-22', '', '2021-07-22', 75, 'NSE/FAOP/39012 (2018-09-28); NSE/FAOP/47854 (2021-03-31)', 'verified', 'Monthly contracts to June 2021 and weekly contracts to July 2021'),
    ('NIFTY', 'NFO', '2019-01-01', '2021-06-24', '2021-09-01', '', 75, 'NSE/FAOP/47854 (2021-03-31) item 4', 'verified', 'Long-dated contracts until their conversion after the June 2021 expiry'),
    ('NIFTY', 'NFO', '2021-04-30', '2021-08-31', '2021-07-23', '2021-08-31', 50, 'NSE/FAOP/47854 (2021-03-31) items 1 and 3', 'verified', 'July 2021 monthly contract and August 2021 contracts'),
    ('NIFTY', 'NFO', '2021-06-25', '2024-04-25', '2021-09-01', '', 50, 'NSE/FAOP/47854 (2021-03-31) item 4; NSE/FAOP/56233 (2023-03-31); NSE/FAOP/61415 (2024-04-02)', 'verified', 'All contracts until every contract moved to 25 on 2024-04-26'),
    ('NIFTY', 'NFO', '2024-04-26', '2024-12-26', '', '2024-12-26', 25, 'NSE/FAOP/61415 (2024-04-02); NSE/FAOP/64625 (2024-10-18)', 'verified', 'Contracts expiring up to the December 2024 monthly expiry'),
    ('NIFTY', 'NFO', '2024-04-26', '2025-01-30', '2025-01-24', '2025-01-31', 25, 'NSE/FAOP/64625 (2024-10-18) annexure', 'verified', 'January 2025 monthly contract: the last monthly expiry on the old lot'),
    ('NIFTY', 'NFO', '2024-04-26', '2024-12-26', '2025-03-01', '', 25, 'NSE/FAOP/64625 (2024-10-18)', 'verified', 'Quarterly and half-yearly contracts until their conversion at the close of 2024-12-26'),
    ('NIFTY', 'NFO', '2024-11-21', '2025-01-23', '2025-01-02', '2025-01-23', 75, 'NSE/FAOP/64625 (2024-10-18) annexure; NSE/FAOP/64990 (2024-11-08)', 'verified', 'January 2025 weekly contracts: the first weekly expiries on the new lot'),
    ('NIFTY', 'NFO', '2024-11-21', '2025-02-28', '2025-02-01', '2025-02-28', 75, 'NSE/FAOP/64625 (2024-10-18) annexure; NSE/FAOP/64990 (2024-11-08)', 'verified', 'February 2025 contracts: the first monthly expiry on the new lot'),
    ('NIFTY', 'NFO', '2024-12-27', '2025-12-30', '2025-03-01', '2025-12-30', 75, 'NSE/FAOP/64625 (2024-10-18); NSE/FAOP/67372 (2025-03-28); NSE/FAOP/70616 (2025-10-03)', 'verified', 'Contracts expiring from March 2025 to the December 2025 monthly expiry'),
    ('NIFTY', 'NFO', '2024-12-27', '2025-12-30', '2026-03-01', '', 75, 'NSE/FAOP/70616 (2025-10-03) annexure', 'verified', 'Quarterly and half-yearly contracts until their conversion at the close of 2025-12-30'),
    ('NIFTY', 'NFO', '2025-10-29', '', '2025-12-31', '2026-02-28', 65, 'NSE/FAOP/70616 (2025-10-03) annexure', 'verified', 'January and February 2026 contracts: listed after 2025-10-28 on the new lot'),
    ('NIFTY', 'NFO', '2025-12-31', '', '2026-03-01', '', 65, 'NSE/FAOP/70616 (2025-10-03); fo_mktlots.csv (2026-11-12)', 'verified', 'All contracts from March 2026'),
    ('BANKNIFTY', 'NFO', '2019-01-01', '2020-06-25', '', '2020-06-25', 20, 'NSE/FAOP/39012 (2018-09-28); NSE/FAOP/44039 (2020-03-31)', 'verified', 'Contracts expiring up to the June 2020 monthly expiry'),
    ('BANKNIFTY', 'NFO', '2019-01-01', '2020-07-23', '2020-06-26', '2020-07-23', 20, 'NSE F&O bhavcopies of 2020-06-26 and 2020-06-30 (open interest of every July 2020 weekly contract a multiple of 20; of the July 2020 monthly contract a multiple of 25); NSE/FAOP/44039 (2020-03-31)', 'verified', 'July 2020 weekly contracts stayed at 20; NSE/FAOP/44039 names the monthly contracts only'),
    ('BANKNIFTY', 'NFO', '2020-05-04', '2023-07-20', '2020-07-24', '2023-07-20', 25, 'NSE/FAOP/44039 (2020-03-31); NSE/FAOP/47854 (2021-03-31); NSE/FAOP/56233 (2023-03-31)', 'verified', 'July 2020 monthly contract to the July 2023 weekly contracts'),
    ('BANKNIFTY', 'NFO', '2020-05-04', '2023-06-29', '2023-09-01', '', 25, 'NSE/FAOP/56233 (2023-03-31) item 4', 'verified', 'Long-dated contracts until their conversion on 2023-06-30'),
    ('BANKNIFTY', 'NFO', '2023-04-28', '2023-08-31', '2023-07-21', '2023-08-31', 15, 'NSE/FAOP/56233 (2023-03-31) items 1 and 3', 'verified', 'July 2023 monthly contract and August 2023 contracts'),
    ('BANKNIFTY', 'NFO', '2023-06-30', '2025-01-31', '2023-09-01', '2025-01-31', 15, 'NSE/FAOP/56233 (2023-03-31) item 4; NSE/FAOP/61415 (2024-04-02); NSE/FAOP/64625 (2024-10-18)', 'verified', 'Contracts expiring from September 2023 to the January 2025 monthly expiry'),
    ('BANKNIFTY', 'NFO', '2023-06-30', '2024-12-24', '2025-03-01', '', 15, 'NSE/FAOP/64625 (2024-10-18)', 'verified', 'Quarterly contracts until their conversion at the close of 2024-12-24'),
    ('BANKNIFTY', 'NFO', '2024-11-21', '2025-02-28', '2025-02-01', '2025-02-28', 30, 'NSE/FAOP/64625 (2024-10-18) annexure; NSE/FAOP/64990 (2024-11-08)', 'verified', 'February 2025 monthly contract: the first monthly expiry on the new lot'),
    ('BANKNIFTY', 'NFO', '2024-12-25', '2025-06-30', '2025-03-01', '2025-06-30', 30, 'NSE/FAOP/64625 (2024-10-18); NSE/FAOP/67372 (2025-03-28)', 'verified', 'Contracts expiring from March to June 2025'),
    ('BANKNIFTY', 'NFO', '2024-12-25', '2025-04-24', '2025-07-01', '', 30, 'NSE/FAOP/67372 (2025-03-28) item 3', 'verified', 'Quarterly contracts until every listed quarterly moved to 35 on 2025-04-25'),
    ('BANKNIFTY', 'NFO', '2025-04-25', '2025-12-30', '2025-07-01', '2025-12-30', 35, 'NSE/FAOP/67372 (2025-03-28); NSE/FAOP/70616 (2025-10-03)', 'verified', 'Contracts expiring from July 2025 to the December 2025 monthly expiry'),
    ('BANKNIFTY', 'NFO', '2025-04-25', '2025-12-30', '2026-03-01', '', 35, 'NSE/FAOP/70616 (2025-10-03) annexure', 'verified', 'Quarterly contracts until their conversion at the close of 2025-12-30'),
    ('BANKNIFTY', 'NFO', '2025-10-29', '', '2025-12-31', '2026-02-28', 30, 'NSE/FAOP/70616 (2025-10-03) annexure', 'verified', 'January and February 2026 contracts: listed after 2025-10-28 on the new lot'),
    ('BANKNIFTY', 'NFO', '2025-12-31', '', '2026-03-01', '', 30, 'NSE/FAOP/70616 (2025-10-03); fo_mktlots.csv (2026-11-12)', 'verified', 'All contracts from March 2026'),
    ('FINNIFTY', 'NFO', '2021-01-11', '2024-07-23', '', '2024-07-23', 40, 'NSE/FAOP/46603 (2020-12-10); NSE/FAOP/46924 (2021-01-06); NSE/FAOP/61415 (2024-04-02)', 'verified', 'From the launch to the weekly contract of 2024-07-23'),
    ('FINNIFTY', 'NFO', '2024-04-26', '2025-01-31', '2024-07-24', '2025-01-31', 25, 'NSE/FAOP/61415 (2024-04-02); NSE/FAOP/64625 (2024-10-18)', 'verified', 'July 2024 monthly contract to the January 2025 monthly contract'),
    ('FINNIFTY', 'NFO', '2024-11-21', '2025-12-30', '2025-02-01', '2025-12-30', 65, 'NSE/FAOP/64625 (2024-10-18); NSE/FAOP/64990 (2024-11-08); NSE/FAOP/70616 (2025-10-03)', 'verified', 'February 2025 to December 2025 monthly contracts'),
    ('FINNIFTY', 'NFO', '2025-10-29', '', '2025-12-31', '', 60, 'NSE/FAOP/70616 (2025-10-03); fo_mktlots.csv (2026-11-12)', 'verified', 'Contracts from January 2026'),
    ('SENSEX', 'BFO', '2023-05-15', '2025-01-03', '', '2025-01-03', 10, 'BSE notice 20230327-65 (2023-03-27); BSE notice 20241021-13 (2024-10-21)', 'verified', 'From the relaunch on 2023-05-15 to the weekly contract of 2025-01-03'),
    ('SENSEX', 'BFO', '2023-05-15', '2024-12-31', '2025-01-25', '2025-01-31', 10, 'BSE notice 20241021-13 (2024-10-21)', 'verified', 'January 2025 monthly contract while it was dated 2025-01-31'),
    ('SENSEX', 'BFO', '2025-01-01', '2025-01-28', '2025-01-22', '2025-01-31', 10, 'BSE notice 20241021-13 (2024-10-21); BSE notice 20241128-70 (2024-11-28)', 'verified', 'January 2025 monthly contract after it was re-dated to 2025-01-28'),
    ('SENSEX', 'BFO', '2024-11-21', '2024-12-31', '2025-01-04', '2025-01-24', 20, 'BSE notice 20241021-13 (2024-10-21)', 'verified', 'Weekly contracts first dated 10 17 and 24 January 2025: the first on the new lot'),
    ('SENSEX', 'BFO', '2025-01-01', '2025-01-21', '2025-01-04', '2025-01-21', 20, 'BSE notice 20241021-13 (2024-10-21); BSE notice 20241128-70 (2024-11-28)', 'verified', 'The same weekly contracts after they were re-dated to 7 14 and 21 January 2025'),
    ('SENSEX', 'BFO', '2024-11-21', '2025-02-28', '2025-02-01', '2025-02-28', 20, 'BSE notice 20241021-13 (2024-10-21)', 'verified', 'February 2025 contracts'),
    ('SENSEX', 'BFO', '2023-05-15', '2024-12-27', '2025-03-01', '', 10, 'BSE notice 20241021-13 (2024-10-21) item 3', 'verified', 'Long-dated contracts until their conversion at the close of 2024-12-27'),
    ('SENSEX', 'BFO', '2024-12-28', '2026-12-31', '2025-03-01', '2026-12-31', 20, 'BSE notice 20241021-13 (2024-10-21); BSE notice 20250401-8 (2025-04-01); BSE F&O bhavcopy of 2026-11-11 (November and December 2026 contracts at 20)', 'verified', 'Contracts expiring from March 2025 to December 2026'),
    ('SENSEX', 'BFO', '2024-12-28', '2026-10-29', '2027-01-01', '', 20, 'BSE notice 20241021-13 (2024-10-21); BSE F&O bhavcopy of 2026-10-29 (the March 2027 contract at 20)', 'verified', 'Long-dated contracts until the revision seen in the bhavcopy of 2026-10-30'),
    ('SENSEX', 'BFO', '2026-10-30', '', '2027-01-01', '', 25, 'BSE F&O bhavcopies of 2026-10-30 and 2026-11-11 (contracts from January 2027 at 25); BSE notice 20260930-58 is reported to announce it but could not be read', 'verified', 'Contracts expiring from January 2027'),
    ('BANKEX', 'BFO', '2023-05-15', '2025-01-31', '', '2025-01-31', 15, 'BSE notice 20230327-65 (2023-03-27); BSE notice 20241021-13 (2024-10-21)', 'verified', 'From the relaunch on 2023-05-15 to the January 2025 monthly contract'),
    ('BANKEX', 'BFO', '2024-11-21', '', '2025-02-01', '', 30, 'BSE notice 20241021-13 (2024-10-21); BSE notice 20250401-8 (2025-04-01); BSE F&O bhavcopy of 2026-11-11 (contracts at 30)', 'verified', 'Contracts from February 2025'),
)

# (symbol, exchange, series, valid_from, valid_to, weekday, source, openalgo_status, note)
_EXPIRY_ROWS = (
    ('NIFTY', 'NFO', 'weekly', '2019-01-01', '2019-02-10', 'NONE', 'NSE/FAOP/39894 (2019-01-07)', 'verified', 'Weekly options were listed from 2019-02-11'),
    ('NIFTY', 'NFO', 'weekly', '2019-02-11', '2025-08-31', 'THU', 'NSE/FAOP/39675 (2018-12-18); NSE/FAOP/39894 (2019-01-07); NSE/FAOP/68589 (2025-06-17)', 'verified', 'First weekly expiry 2019-02-14'),
    ('NIFTY', 'NFO', 'weekly', '2025-09-01', '', 'TUE', 'NSE/FAOP/68589 (2025-06-17); NSE/FAOP/68747 (2025-06-25); NSE/FAOP/73928 (2026-04-28)', 'verified', 'First Tuesday weekly expiry 2025-09-02'),
    ('NIFTY', 'NFO', 'monthly', '2019-01-01', '2025-08-31', 'THU', 'NSE/FAOP/44482 (2020-05-27); NSE/FAOP/65336 (2024-11-29); NSE/FAOP/68589 (2025-06-17)', 'verified', ''),
    ('NIFTY', 'NFO', 'monthly', '2025-09-01', '', 'TUE', 'NSE/FAOP/68589 (2025-06-17); NSE/FAOP/68747 (2025-06-25); NSE/FAOP/73928 (2026-04-28)', 'verified', ''),
    ('BANKNIFTY', 'NFO', 'weekly', '2019-01-01', '2023-09-03', 'THU', 'NSE/FAOP/32329 (2016-05-05); NSE/FAOP/57540 (2023-07-12)', 'verified', ''),
    ('BANKNIFTY', 'NFO', 'weekly', '2023-09-04', '2024-11-13', 'WED', 'NSE/FAOP/57540 (2023-07-12); NSE/FAOP/64506 (2024-10-10)', 'verified', 'First Wednesday expiry 2023-09-06; last weekly expiry 2024-11-13'),
    ('BANKNIFTY', 'NFO', 'weekly', '2024-11-14', '', 'NONE', 'NSE/FAOP/64506 (2024-10-10)', 'verified', 'Weekly contracts discontinued'),
    ('BANKNIFTY', 'NFO', 'monthly', '2019-01-01', '2024-02-29', 'THU', 'NSE/FAOP/44482 (2020-05-27); NSE/FAOP/60011 (2023-12-28)', 'verified', ''),
    ('BANKNIFTY', 'NFO', 'monthly', '2024-03-01', '2024-12-31', 'WED', 'NSE/FAOP/60011 (2023-12-28); NSE/FAOP/65336 (2024-11-29)', 'verified', 'First Wednesday monthly expiry 2024-03-27'),
    ('BANKNIFTY', 'NFO', 'monthly', '2025-01-01', '2025-08-31', 'THU', 'NSE/FAOP/65336 (2024-11-29); NSE/FAOP/68589 (2025-06-17)', 'verified', ''),
    ('BANKNIFTY', 'NFO', 'monthly', '2025-09-01', '', 'TUE', 'NSE/FAOP/68589 (2025-06-17); NSE/FAOP/68747 (2025-06-25)', 'verified', ''),
    ('FINNIFTY', 'NFO', 'weekly', '2021-01-11', '2021-10-14', 'THU', 'NSE/FAOP/46603 (2020-12-10); NSE/FAOP/49595 (2021-09-15)', 'verified', 'Listed from 2021-01-11'),
    ('FINNIFTY', 'NFO', 'weekly', '2021-10-15', '2024-11-19', 'TUE', 'NSE/FAOP/49595 (2021-09-15); NSE/FAOP/64506 (2024-10-10)', 'verified', 'First Tuesday expiry 2021-10-19; last weekly expiry 2024-11-19'),
    ('FINNIFTY', 'NFO', 'weekly', '2024-11-20', '', 'NONE', 'NSE/FAOP/64506 (2024-10-10)', 'verified', 'Weekly contracts discontinued'),
    ('FINNIFTY', 'NFO', 'monthly', '2021-01-11', '2021-09-30', 'THU', 'NSE/FAOP/46603 (2020-12-10); NSE/FAOP/49595 (2021-09-15)', 'verified', 'Ends with the September 2021 expiry so that a month has one monthly date'),
    ('FINNIFTY', 'NFO', 'monthly', '2021-10-01', '2024-12-31', 'TUE', 'NSE/FAOP/49595 (2021-09-15); NSE/FAOP/65336 (2024-11-29)', 'verified', 'First Tuesday monthly expiry 2021-10-26'),
    ('FINNIFTY', 'NFO', 'monthly', '2025-01-01', '2025-08-31', 'THU', 'NSE/FAOP/65336 (2024-11-29); NSE/FAOP/68589 (2025-06-17)', 'verified', ''),
    ('FINNIFTY', 'NFO', 'monthly', '2025-09-01', '', 'TUE', 'NSE/FAOP/68589 (2025-06-17)', 'verified', ''),
    ('SENSEX', 'BFO', 'weekly', '2023-05-15', '2025-01-03', 'FRI', 'BSE notice 20230327-65 (2023-03-27); BSE notice 20241128-70 (2024-11-28)', 'verified', 'From the relaunch: Friday contracts generated at the close of 2023-05-12 and listed from 2023-05-15 (BSE notice 20230327-65); the contract of 2025-01-03 stayed on Friday'),
    ('SENSEX', 'BFO', 'weekly', '2025-01-04', '2025-08-31', 'TUE', 'BSE notice 20241128-70 (2024-11-28); BSE notice 20250623-59 (2025-06-23)', 'verified', 'First Tuesday expiry 2025-01-07'),
    ('SENSEX', 'BFO', 'weekly', '2025-09-01', '', 'THU', 'BSE notice 20250617-11 (2025-06-17); BSE notice 20250623-59 (2025-06-23)', 'verified', 'First Thursday expiry 2025-09-04'),
    ('SENSEX', 'BFO', 'monthly', '2023-05-15', '2024-12-31', 'FRI', 'BSE notice 20230327-65 (2023-03-27); BSE notice 20241128-70 (2024-11-28)', 'verified', 'From the relaunch: Friday contracts generated at the close of 2023-05-12 and listed from 2023-05-15 (BSE notice 20230327-65)'),
    ('SENSEX', 'BFO', 'monthly', '2025-01-01', '2025-08-31', 'TUE', 'BSE notice 20241128-70 (2024-11-28); BSE notice 20250623-59 (2025-06-23)', 'verified', ''),
    ('SENSEX', 'BFO', 'monthly', '2025-09-01', '', 'THU', 'BSE notice 20250617-11 (2025-06-17); BSE notice 20250623-59 (2025-06-23)', 'verified', ''),
    ('BANKEX', 'BFO', 'weekly', '2023-05-15', '2023-10-13', 'FRI', 'BSE notice 20230327-65 (2023-03-27); BSE notice 20230830-8 (2023-08-30)', 'verified', 'From the relaunch on 2023-05-15. The Friday contracts still listed on 2023-10-13 (expiring after it) all stopped trading that day (BSE notice 20230830-8); which ones were listed is not known, so they are not covered'),
    ('BANKEX', 'BFO', 'weekly', '2023-10-14', '2024-11-18', 'MON', 'BSE notice 20230830-8 (2023-08-30); BSE notice 20241003-42 (2024-10-03)', 'verified', 'First Monday expiry 2023-10-16; last weekly expiry 2024-11-18; Monday contracts were generated at the close of 2023-10-13 and listed from 2023-10-16 (BSE notice 20230830-8)'),
    ('BANKEX', 'BFO', 'weekly', '2024-11-19', '', 'NONE', 'BSE notice 20241003-42 (2024-10-03)', 'verified', 'Weekly contracts discontinued'),
    ('BANKEX', 'BFO', 'monthly', '2023-05-15', '2023-09-30', 'FRI', 'BSE notice 20230327-65 (2023-03-27); BSE notice 20230830-8 (2023-08-30)', 'verified', 'From the relaunch on 2023-05-15. The Friday contracts still listed on 2023-10-13 (expiring after it) all stopped trading that day (BSE notice 20230830-8); which ones were listed is not known, so they are not covered'),
    ('BANKEX', 'BFO', 'monthly', '2023-10-01', '2024-12-31', 'MON', 'BSE notice 20230830-8 (2023-08-30); BSE notice 20241128-70 (2024-11-28)', 'verified', 'From the October 2023 expiry (2023-10-30); Monday contracts were generated at the close of 2023-10-13 and listed from 2023-10-16 (BSE notice 20230830-8)'),
    ('BANKEX', 'BFO', 'monthly', '2025-01-01', '2025-08-31', 'TUE', 'BSE notice 20241128-70 (2024-11-28); BSE notice 20250623-59 (2025-06-23)', 'verified', ''),
    ('BANKEX', 'BFO', 'monthly', '2025-09-01', '', 'THU', 'BSE notice 20250623-59 (2025-06-23)', 'verified', ''),
)

# (symbol, exchange, valid_from, valid_to, strike_step, source, openalgo_status, note)
_STRIKE_ROWS = (
    ('NIFTY', 'NFO', '2019-01-01', '', 50, 'NSE/FAOP/37689 (2018-05-04); NSE/FAOP/73928 (2026-04-28)', 'verified', 'Quarterly and half-yearly contracts use wider intervals'),
    ('BANKNIFTY', 'NFO', '2019-01-01', '', 100, 'NSE/FAOP/37689 (2018-05-04); NSE/FAOP/42646 (2019-11-14); NSE/FAOP/73928 (2026-04-28)', 'verified', 'From 2022-07-01 strikes further from the money are 500 apart (NSE/FAOP/52473)'),
    ('FINNIFTY', 'NFO', '2021-01-11', '2022-10-18', 100, 'NSE/FAOP/46603 (2020-12-10); NSE/FAOP/53728 (2022-09-16)', 'verified', ''),
    ('FINNIFTY', 'NFO', '2022-10-19', '', 50, 'NSE/FAOP/53728 (2022-09-16); NSE/FAOP/73928 (2026-04-28)', 'verified', 'Middle-month and far-month contracts are 100 apart'),
    ('SENSEX', 'BFO', '2023-05-15', '2026-11-11', 100, 'BSE contract specifications page states 100 as of 2026-11-12 only', 'unverified', 'No dated BSE document for the interval between the relaunch and 2026-11-12 was read'),
    ('SENSEX', 'BFO', '2026-11-12', '', 100, 'BSE contract specifications page (bseindia.com; read 2026-11-12)', 'verified', ''),
    ('BANKEX', 'BFO', '2023-05-15', '2026-11-11', 100, 'BSE contract specifications page states 100 as of 2026-11-12 only', 'unverified', 'No dated BSE document for the interval between the relaunch and 2026-11-12 was read'),
    ('BANKEX', 'BFO', '2026-11-12', '', 100, 'BSE contract specifications page (bseindia.com; read 2026-11-12)', 'verified', ''),
)


def _as_date(value, what: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    converter = getattr(value, "to_pydatetime", None)
    if converter is not None:
        try:
            converted = converter()
        except (ValueError, OSError) as exc:
            raise ValueError(f"{what} is not a date.") from exc
        if isinstance(converted, datetime):
            return converted.date()
        if isinstance(converted, date):
            return converted
    text = str(value).strip()
    if not text or text.lower() in {"none", "nan", "nat"}:
        raise ValueError(f"{what} is not a date.")
    try:
        return date.fromisoformat(text[:10])
    except ValueError as exc:
        raise ValueError(f"{what} is not a date.") from exc


def _parse_bound(text: str) -> Optional[date]:
    return date.fromisoformat(text) if text else None


def _covers(start: Optional[date], end: Optional[date], day: date) -> bool:
    if start is not None and day < start:
        return False
    if end is not None and day > end:
        return False
    return True


def _span_width(start: Optional[date], end: Optional[date]) -> int:
    if start is None and end is None:
        return 10**9
    left = start or date(1900, 1, 1)
    right = end or date(2100, 1, 1)
    return (right - left).days


def normalize_symbol(symbol: str) -> str:
    """Canonical underlying symbol, or ``ValueError`` when it is not one of the five."""
    key = " ".join(str(symbol or "").strip().upper().split())
    found = _SYMBOL_ALIASES.get(key)
    if found is not None:
        return found
    from quantdesk.costs.instruments import match_underlying
    extra = match_underlying(key)
    if extra is not None:
        return extra
    raise ValueError(
        f"Unknown symbol {symbol!r}. Expected one of {', '.join(SYMBOLS)}, "
        "or a symbol you added in Settings."
    )


def _compiled_lots():
    compiled = []
    for symbol, exchange, valid_from, valid_to, expiry_from, expiry_to, lot_size, source, status, note in _LOT_ROWS:
        compiled.append({
            "symbol": symbol,
            "exchange": exchange,
            "valid_from": date.fromisoformat(valid_from),
            "valid_to": _parse_bound(valid_to),
            "expiry_from": _parse_bound(expiry_from),
            "expiry_to": _parse_bound(expiry_to),
            "value": int(lot_size),
            "source": source,
            "openalgo_status": status,
            "note": note,
        })
    return tuple(compiled)


def _compiled_expiries():
    compiled = []
    for symbol, exchange, series, valid_from, valid_to, weekday, source, status, note in _EXPIRY_ROWS:
        compiled.append({
            "symbol": symbol,
            "exchange": exchange,
            "series": series,
            "valid_from": date.fromisoformat(valid_from),
            "valid_to": _parse_bound(valid_to),
            "value": _WEEKDAYS[weekday],
            "code": weekday,
            "source": source,
            "openalgo_status": status,
            "note": note,
        })
    return tuple(compiled)


def _compiled_strikes():
    compiled = []
    for symbol, exchange, valid_from, valid_to, strike_step, source, status, note in _STRIKE_ROWS:
        compiled.append({
            "symbol": symbol,
            "exchange": exchange,
            "valid_from": date.fromisoformat(valid_from),
            "valid_to": _parse_bound(valid_to),
            "value": int(strike_step),
            "source": source,
            "openalgo_status": status,
            "note": note,
        })
    return tuple(compiled)


_LOTS = _compiled_lots()
_EXPIRIES = _compiled_expiries()
_STRIKES = _compiled_strikes()


def seed_tables() -> dict:
    """Raw OpenAlgo-derived rows. Settings seeds from these and does not rewrite them."""
    return {"lots": _LOT_ROWS, "expiries": _EXPIRY_ROWS, "strikes": _STRIKE_ROWS}


def compiled_seed_lots():
    """Compiled lot rows used when Settings has no instrument override."""
    return _LOTS


def compiled_seed_expiries():
    return _EXPIRIES


def compiled_seed_strikes():
    return _STRIKES


def _active_lots(segment: str | None = None):
    from quantdesk.costs.instruments import active_lot_rows
    return active_lot_rows(segment)


def _active_expiries(segment: str | None = None):
    from quantdesk.costs.instruments import active_expiry_rows
    return active_expiry_rows(segment)


def _active_strikes(segment: str | None = None):
    from quantdesk.costs.instruments import active_strike_rows
    return active_strike_rows(segment)


def _pick(rows: list[dict], value_key: str = "value") -> dict:
    if not rows:
        raise LookupError("no reference row")

    def width(row: dict) -> int:
        # Lot rows carry an expiry window. A tighter window is the contract that date belongs to.
        if "expiry_from" in row:
            return _span_width(row["expiry_from"], row["expiry_to"])
        return _span_width(row["valid_from"], row["valid_to"])

    best = min(width(row) for row in rows)
    chosen = [row for row in rows if width(row) == best]
    values = {row[value_key] for row in chosen}
    if len(values) != 1:
        raise LookupError("more than one reference row matches and they disagree")
    chosen.sort(key=lambda row: row["valid_from"], reverse=True)
    return chosen[0]


def _lot_row(symbol: str, on: date, expiry: date, segment: str | None = None) -> dict:
    matched = [
        row for row in _active_lots(segment)
        if row["symbol"] == symbol
        and _covers(row["valid_from"], row["valid_to"], on)
        and _covers(row["expiry_from"], row["expiry_to"], expiry)
    ]
    if not matched:
        raise LookupError(
            f"No lot size for {symbol} traded on {on.isoformat()} expiring {expiry.isoformat()}."
        )
    try:
        return _pick(matched)
    except LookupError as exc:
        raise LookupError(
            f"Lot size for {symbol} on {on.isoformat()} (expiry {expiry.isoformat()}) is ambiguous."
        ) from exc


def _expiry_row(symbol: str, on: date, series: str, segment: str | None = None) -> dict:
    key = str(series or "weekly").strip().lower()
    if key in {"week", "w"}:
        key = "weekly"
    elif key in {"month", "m"}:
        key = "monthly"
    if key not in {"weekly", "monthly"}:
        raise ValueError('series must be "weekly" or "monthly".')
    matched = [
        row for row in _active_expiries(segment)
        if row["symbol"] == symbol and row["series"] == key and _covers(row["valid_from"], row["valid_to"], on)
    ]
    if not matched:
        raise LookupError(
            f"No {key} expiry weekday for {symbol} on {on.isoformat()}."
        )
    try:
        return _pick(matched)
    except LookupError as exc:
        raise LookupError(
            f"Expiry weekday for {symbol} {key} on {on.isoformat()} is ambiguous."
        ) from exc


def _strike_row(symbol: str, on: date, segment: str | None = None) -> dict:
    matched = [
        row for row in _active_strikes(segment)
        if row["symbol"] == symbol and _covers(row["valid_from"], row["valid_to"], on)
    ]
    if not matched:
        raise LookupError(f"No strike step for {symbol} on {on.isoformat()}.")
    try:
        return _pick(matched)
    except LookupError as exc:
        raise LookupError(f"Strike step for {symbol} on {on.isoformat()} is ambiguous.") from exc


def _verification(table: str, symbol: str, on: date, value, series: str) -> str:
    """Document read for this lookup, or ``""`` when this change did not re-read one."""
    if table == "lot_size" and symbol == "NIFTY" and on == date(2024, 4, 25) and value == 50:
        return (
            "NSE/FAOP/61415 (2024-04-02): the NIFTY monthly expiry of 2024-04-25 "
            "was not revised and stays at lot 50."
        )
    if table == "lot_size" and symbol == "NIFTY" and on in (date(2024, 5, 2), date(2024, 5, 30)) and value == 25:
        return (
            "NSE/FAOP/61415 (2024-04-02): from the trade date 2024-04-26 the NIFTY lot is 25. "
            "The first revised weekly expiry is 2024-05-02 and the first revised monthly expiry is 2024-05-30."
        )
    if table == "lot_size" and symbol == "FINNIFTY" and on == date(2024, 7, 23) and value == 40:
        return (
            "NSE/FAOP/61415 (2024-04-02): FINNIFTY weekly contracts expiring up to 2024-07-23 "
            "stay at lot 40."
        )
    if table == "lot_size" and symbol == "FINNIFTY" and on == date(2024, 7, 30) and value == 25:
        return (
            "NSE/FAOP/61415 (2024-04-02): the first FINNIFTY monthly expiry on the revised lot is 2024-07-30."
        )
    if table == "lot_size" and symbol == "FINNIFTY" and on == date(2024, 8, 6) and value == 25:
        return (
            "NSE/FAOP/61415 (2024-04-02): FINNIFTY weekly contracts from the expiry of 2024-08-06 use lot 25."
        )
    if table == "expiry_weekday" and symbol == "NIFTY" and series in {"weekly", "monthly"}:
        if date(2025, 6, 17) <= on <= date(2025, 8, 31) and value == "Thursday":
            return (
                "NSE/FAOP/68589 (2025-06-17) and NSE/FAOP/68685 (2025-06-23): NIFTY contracts "
                "expiring on or before 2025-08-31 stay on Thursday. Checked for dates from the circular."
            )
        if on >= date(2025, 9, 1) and value == "Tuesday":
            return (
                "NSE/FAOP/68589 (2025-06-17) and NSE/FAOP/68685 (2025-06-23): NIFTY weekly and "
                "monthly expiries on or after 2025-09-01 are Tuesday."
            )
    if table == "expiry_weekday" and symbol == "SENSEX" and series == "weekly":
        if date(2025, 6, 23) <= on <= date(2025, 8, 31) and value == "Tuesday":
            return (
                "BSE notice 20250623-59 (2025-06-23): SENSEX weekly contracts expiring on or "
                "before 2025-08-31 stay on Tuesday."
            )
        if on >= date(2025, 9, 1) and value == "Thursday":
            return (
                "BSE notice 20250623-59 (2025-06-23): the SENSEX weekly expiry of 2025-09-02 "
                "was revised to Thursday 2025-09-04, and later weekly expiries are Thursday."
            )
    if table == "expiry_weekday" and symbol == "SENSEX" and series == "monthly" and on >= date(2025, 9, 1) and value == "Thursday":
        return (
            "BSE notice 20250623-59 (2025-06-23): SENSEX monthly expiry is the last Thursday from September 2025."
        )
    if table == "expiry_weekday" and symbol == "BANKEX" and series == "monthly" and on >= date(2025, 9, 1) and value == "Thursday":
        return (
            "BSE notice 20250623-59 (2025-06-23): the BANKEX monthly expiry of 2025-09-30 "
            "was revised to the last Thursday, 2025-09-25."
        )
    if (
        table == "expiry_weekday"
        and symbol in {"BANKNIFTY", "FINNIFTY"}
        and series == "monthly"
        and on >= date(2025, 9, 1)
        and value == "Tuesday"
    ):
        return (
            "NSE/FAOP/68685 (2025-06-23): BANKNIFTY and FINNIFTY monthly expiries on or after "
            "2025-09-01 are the last Tuesday."
        )
    return ""


def _describe(table: str, row: dict, on: date, series: str) -> dict:
    checked = _verification(table, row["symbol"], on, row["value"], series)
    if row.get("user"):
        # Date-specific circular text stays QuantDesk's status. The Settings
        # checkbox is a separate attestation. OpenAlgo's flag is not either one.
        user_marked = bool(row.get("verified"))
        openalgo = row.get("openalgo_status") or "unverified"
        if openalgo not in {"verified", "unverified"}:
            openalgo = "unverified"
        if checked:
            status = "verified"
            checked_against = checked
        elif user_marked:
            status = "verified"
            checked_against = "Marked verified in Settings."
        else:
            status = "unverified"
            checked_against = ""
        return {
            "value": row["value"],
            "source": row.get("source") or "",
            "status": status,
            "openalgo_status": openalgo,
            "checked_against": checked_against,
            "note": row.get("note") or "",
            "symbol": row["symbol"],
            "exchange": row.get("exchange") or "",
        }
    return {
        "value": row["value"],
        "source": row["source"],
        "status": "verified" if checked else "unverified",
        "openalgo_status": row["openalgo_status"],
        "checked_against": checked,
        "note": row["note"],
        "symbol": row["symbol"],
        "exchange": row["exchange"],
    }


def lot_size(symbol: str, on, expiry=None, *, segment: str | None = None) -> int:
    """Lot size in units for ``symbol`` on trade date ``on``.

    ``expiry`` is the contract expiry. When it is omitted, ``on`` is the expiry
    too, so this is the lot of the contract that expires that day. Two contracts
    of one index can have different lots on the same trade date; pass ``expiry``
    to pick one. See the module docstring.
    """
    name = normalize_symbol(symbol)
    traded = _as_date(on, "on")
    expires = traded if expiry is None else _as_date(expiry, "expiry")
    return int(_lot_row(name, traded, expires, segment)["value"])


def expiry_weekday(symbol: str, on, series: str = "weekly", *, segment: str | None = None) -> Optional[str]:
    """Expiry weekday of ``symbol`` for a date in that rule's period.

    ``series`` is ``"weekly"`` (the default) or ``"monthly"``. Returns a weekday
    name, or ``None`` when the series is not listed. See the module docstring.
    """
    name = normalize_symbol(symbol)
    day = _as_date(on, "on")
    return _expiry_row(name, day, series, segment)["value"]


def strike_step(symbol: str, on, *, segment: str | None = None) -> int:
    """Near-the-money strike interval, in index points, for ``symbol`` on ``on``."""
    name = normalize_symbol(symbol)
    day = _as_date(on, "on")
    return int(_strike_row(name, day, segment)["value"])


def reference_source(table: str, symbol: str, on, expiry=None, series: str = "weekly", *, segment: str | None = None) -> dict:
    """Source and verification status for one lookup. See the module docstring."""
    kind = str(table or "").strip().lower()
    name = normalize_symbol(symbol)
    day = _as_date(on, "on")
    if kind == "lot_size":
        expires = day if expiry is None else _as_date(expiry, "expiry")
        row = _lot_row(name, day, expires, segment)
        return _describe(kind, row, day, "weekly")
    if kind == "expiry_weekday":
        row = _expiry_row(name, day, series, segment)
        resolved = str(series or "weekly").strip().lower()
        if resolved in {"week", "w"}:
            resolved = "weekly"
        elif resolved in {"month", "m"}:
            resolved = "monthly"
        return _describe(kind, row, day, resolved)
    if kind == "strike_step":
        row = _strike_row(name, day, segment)
        return _describe(kind, row, day, "weekly")
    raise ValueError('table must be "lot_size", "expiry_weekday" or "strike_step".')
