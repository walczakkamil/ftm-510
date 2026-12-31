import csv
import re
import unicodedata
import requests

API_URL = "https://przemienniki.eu/api/export/json?mode=fm,c4fm&status=working"
OUTPUT_FILE = "FTM510_IMPORT.csv"
MAX_CHANNELS = 999

# Wartość w kolumnie Offset Direction dla przemienników cross-band (tryb Split)
CROSSBAND_OFFSET_DIR = "-/+"

# Standardowa lista 50 tonów CTCSS obsługiwanych przez Yaesu FTM-510 / ADMS-18
VALID_CTCSS = {
    "67.0", "69.3", "71.9", "74.4", "77.0", "79.7", "82.5", "85.4", "88.5", "91.5",
    "94.8", "97.4", "100.0", "103.5", "107.2", "110.9", "114.8", "118.8", "123.0", "127.3",
    "131.8", "136.5", "141.3", "146.2", "151.4", "156.7", "159.8", "162.2", "165.5", "167.9",
    "171.3", "173.8", "177.3", "179.9", "183.5", "186.2", "189.9", "192.8", "196.6", "199.5",
    "203.5", "206.5", "210.7", "218.1", "225.7", "229.1", "233.6", "241.8", "250.3", "254.1",
}


def is_supported_band(freq: float) -> bool:
  """Zwraca True tylko dla pasm 2m (144-146 MHz) i 70cm (430-440 MHz)."""
  return (144.0 <= freq <= 146.0) or (430.0 <= freq <= 440.0)


def to_ascii(text: str, max_len: int) -> str:
  if not text:
    return ""
  replacements = {
      "ą": "a", "ć": "c", "ę": "e", "ł": "l", "ń": "n", "ó": "o", "ś": "s", "ź": "z", "ż": "z",
      "Ą": "A", "Ć": "C", "Ę": "E", "Ł": "L", "Ń": "N", "Ó": "O", "Ś": "S", "Ź": "Z", "Ż": "Z",
  }
  for k, v in replacements.items():
    text = text.replace(k, v)
  text = (
      unicodedata.normalize("NFKD", text)
      .encode("ascii", "ignore")
      .decode("ascii")
  )
  text = re.sub(r'[,"\r\n]+', " ", text).strip()
  return text[:max_len]


def format_freq(freq: float) -> str:
  return f"{freq:.5f}"


def format_offset(offset: float) -> str:
  return f"{offset:.2f}"


def parse_ctcss(ctcss_val) -> tuple[str, str]:
  """Zwraca (tone_mode, ctcss_str). Jeśli tonu brak lub jest spoza listy Yaesu -> OFF, 100.0 Hz."""
  if not ctcss_val or ctcss_val is False:
    return "OFF", "100.0 Hz"
  try:
    normalized = f"{float(ctcss_val):.1f}"
    if normalized in VALID_CTCSS:
      return "TONE", f"{normalized} Hz"
    else:
      return "OFF", "100.0 Hz"
  except (ValueError, TypeError):
    return "OFF", "100.0 Hz"


def snap_to_step(freq: float, step_mhz: float = 0.0125) -> float:
  """Zaokrągla częstotliwość do najbliższego kroku (domyślnie 12.5 kHz)."""
  return round(round(freq / step_mhz) * step_mhz, 5)


def build_row(channel_no: int, item: dict) -> tuple[list | None, str | None]:
  radio_rx = item.get("tx_frequency")
  radio_tx = item.get("rx_frequency")
  callsign = to_ascii(str(item.get("callsign", "")), 16)

  if not radio_rx or not radio_tx:
    return None, f"{callsign}: brak czestotliwosci"

  try:
    radio_rx = snap_to_step(float(radio_rx))
    radio_tx = snap_to_step(float(radio_tx))
  except (ValueError, TypeError):
    return None, f"{callsign}: bledny format czestotliwosci"

  # 1. Filtrowanie pasm 2m / 70cm
  if not (is_supported_band(radio_rx) and is_supported_band(radio_tx)):
    return None, f"{callsign}: nieobslugiwane pasmo ({radio_rx}/{radio_tx} MHz)"

  # 2. Wyliczanie shiftu oraz obsługa cross-bandów (Split)
  diff = round(radio_tx - radio_rx, 5)
  same_band = (144.0 <= radio_rx <= 146.0 and 144.0 <= radio_tx <= 146.0) or (
      430.0 <= radio_rx <= 440.0 and 430.0 <= radio_tx <= 440.0
  )

  if not same_band:
    # Przemiennik cross-band (np. RX 2m, TX 70cm) -> tryb Split
    offset_dir = CROSSBAND_OFFSET_DIR
    offset_freq = "0.60" if radio_rx < 200.0 else "7.60"
  elif abs(diff) < 0.0001:
    offset_dir = "OFF"
    offset_freq = "0.60" if radio_rx < 200.0 else "7.60"
  elif abs(diff) > 10.0:
    # Zabezpieczenie przed błędnym wpisem w API o dużym offsecie w ramach jednego pasma
    offset_dir = CROSSBAND_OFFSET_DIR
    offset_freq = "0.60" if radio_rx < 200.0 else "7.60"
  elif diff < 0:
    offset_dir = "-RPT"
    offset_freq = format_offset(abs(diff))
  else:
    offset_dir = "+RPT"
    offset_freq = format_offset(abs(diff))

  # 3. Tryby pracy (FM / C4FM / AMS)
  modes = [m.lower() for m in item.get("modes", [])]
  has_fm = "fm" in modes
  has_c4fm = "c4fm" in modes

  if has_fm and has_c4fm:
    op_mode = "FM"
    dig_analog = "AMS"
  elif has_c4fm:
    op_mode = "FM"
    dig_analog = "DN"
  else:
    op_mode = "FM"
    dig_analog = "FM"

  # 4. Walidacja CTCSS
  rx_ctcss = item.get("rx_ctcss")
  tone_mode, ctcss_str = parse_ctcss(rx_ctcss)

  qth = to_ascii(str(item.get("qth", "")), 30)
  locator = to_ascii(str(item.get("locator", "")), 10)
  comment = to_ascii(f"{qth} {locator}", 40)

  step = "12.5KHz" if (144.0 <= radio_rx <= 146.0) else "25.0KHz"

  row = [
      channel_no,             # 1. Channel No
      format_freq(radio_rx),  # 2. Receive Frequency
      format_freq(radio_tx),  # 3. Transmit Frequency
      offset_freq,            # 4. Offset Frequency (2 miejsca po przecinku)
      offset_dir,             # 5. Offset Direction (-RPT / +RPT / OFF / -/+)
      op_mode,                # 6. Operating Mode
      dig_analog,             # 7. DIG/ANALOG
      callsign,               # 8. Name (czyste ASCII)
      tone_mode,              # 9. Tone Mode
      ctcss_str,              # 10. CTCSS Frequency
      "023",                  # 11. DCS Code
      "1500 Hz",              # 12. User CTCSS
      "RX 00",                # 13. RX DG-ID
      "TX 00",                # 14. TX DG-ID
      "HIGH",                 # 15. Tx Power
      "OFF",                  # 16. M-GRP
      "YES",                  # 17. SCAN
      step,                   # 18. Step
      "OFF",                  # 19. Narrow
      "OFF",                  # 20. Clock Shift
      comment,                # 21. Comment (czyste ASCII)
      0,                      # 22. Flaga końca rekordu ADMS-18
  ]
  return row, None


def empty_row(channel_no: int) -> list:
  return [channel_no] + [""] * 20 + [0]


def main():
  print("Pobieranie danych z przemienniki.eu...")
  resp = requests.get(API_URL, timeout=30)
  resp.raise_for_status()
  data = resp.json()

  data.sort(key=lambda x: str(x.get("callsign", "")))

  rows = []
  skipped = []
  ch = 1

  for item in data:
    if ch > MAX_CHANNELS:
      break
    row, reason = build_row(ch, item)
    if row:
      rows.append(row)
      ch += 1
    elif reason:
      skipped.append(reason)

  filled_count = ch - 1
  while ch <= MAX_CHANNELS:
    rows.append(empty_row(ch))
    ch += 1

  with open(OUTPUT_FILE, mode="w", newline="", encoding="ascii") as f:
    writer = csv.writer(
        f, delimiter=",", lineterminator="\n", quoting=csv.QUOTE_MINIMAL
    )
    writer.writerows(rows)

  print(f"Gotowe! Zapisano {OUTPUT_FILE} (zaimportowano: {filled_count}/999, pominieto: {len(skipped)})")
  if skipped:
    print("Pominięte rekordy:")
    for s in skipped[:10]:
      print(" -", s)


if __name__ == "__main__":
  main()
