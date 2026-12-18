# 🤖 টেলিগ্রাম-কন্ট্রোলড ক্রিপ্টো ফিউচার্স পেপার ট্রেডিং বট

**Binance USDT-M Futures সিমুলেশন | Firestore পারসিস্টেন্স | সম্পূর্ণ বাংলা UI | ১০০% ফ্রি**

এই বটটি **ডেমো (পেপার) ট্রেডিং** করে — লাইভ মার্কেট ডেটা ব্যবহার করে Binance USDT-M Futures-এর নিয়ম হুবহু সিমুলেট করে (Post-Only LIMIT, STOP_MARKET, Maker/Taker ফি, স্লিপেজ, ফান্ডিং ফি, আইসোলেটেড মার্জিন, লিকুইডেশন)। কোনো রিয়েল টাকা লাগে না, Binance API key-ও লাগে না।

---

## 📑 সূচিপত্র

1. [যা যা লাগবে](#1-যা-যা-লাগবে)
2. [টেলিগ্রাম বট তৈরি (@BotFather)](#2-টেলিগ্রাম-বট-তৈরি)
3. [নিজের Telegram User ID বের করা](#3-নিজের-telegram-user-id-বের-করা)
4. [ফায়ারবেজ (Spark ফ্রি) সেটআপ + serviceAccountKey.json](#4-ফায়ারবেজ-সেটআপ)
5. [PC-তে চালানো (Windows/Linux)](#5-pc-তে-চালানো)
6. [Android Termux-এ ২৪/৭ চালানো](#6-android-termux-এ-চালানো)
7. [Oracle Cloud ফ্রি VPS-এ ২৪/৭ চালানো (systemd)](#7-oracle-cloud-ফ্রি-vps)
8. [কমান্ড লিস্ট ও ব্যবহার গাইড](#8-কমান্ড-লিস্ট)
9. [ডেমো → টেস্টনেট → লাইভ যাত্রা](#9-ডেমো--টেস্টনেট--লাইভ)
10. [গুরুত্বপূর্ণ নোট ও সতর্কতা](#10-গুরুত্বপূর্ণ-নোট)

---

## 1. যা যা লাগবে

| জিনিস | খরচ | কোথায় |
|---|---|---|
| Python 3.11+ | ফ্রি | python.org |
| Telegram Bot Token | ফ্রি | @BotFather |
| Firebase Spark (Cloud Firestore) | ফ্রি | console.firebase.google.com |
| Binance পাবলিক মার্কেট ডেটা | ফ্রি (API key লাগে না) | fapi.binance.com / fstream.binance.com |

❌ কোনো পেইড API নেই। ✅ ডেমো মোডে Binance API key এমনও লাগে না।

---

## 2. টেলিগ্রাম বট তৈরি

1. Telegram-এ **@BotFather** ওপেন করুন।
2. `/newbot` লিখে পাঠান।
3. বটের একটি **নাম** দিন (যেমন: `My Futures Paper Bot`)।
4. একটি **username** দিন — শেষে অবশ্যই `bot` থাকতে হবে (যেমন: `my_futures_paper_bot`)।
5. BotFather আপনাকে একটি **টোকেন** দেবে, যেমন:
   ```
   1234567890:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw
   ```
6. এই টোকেনটি কপি করে রাখুন — এটাই `.env`-এর `TELEGRAM_BOT_TOKEN`।
7. ⚠️ টোকেন কাউকে দেবেন না — এটা বটের সম্পূর্ণ নিয়ন্ত্রণ।

---

## 3. নিজের Telegram User ID বের করা

1. Telegram-এ **@userinfobot** ওপেন করুন (অথবা @RawDataBot)।
2. যেকোনো মেসেজ দিন — এটি `Id: 123456789` এর মতো আপনার ইউজার আইডি দেখাবে।
3. এই সংখ্যাটাই `.env`-এর `ALLOWED_TELEGRAM_USER_ID`।
4. 🔒 **শুধু এই আইডির মালিক** বটে কমান্ড দিতে পারবে — অন্য কেউ মেসেজ দিলে বট সাইলেন্টলি ইগনোর করবে এবং Firestore-এ লগ করবে।

---

## 4. ফায়ারবেজ সেটআপ

### ধাপ ১: প্রজেক্ট তৈরি
1. https://console.firebase.google.com এ যান → **Add project**।
2. নাম দিন (যেমন: `futures-paper-bot`) → Google Analytics **Disable** করতে পারেন → **Create**।
3. **Spark (ফ্রি)** প্ল্যানেই থাকবেন — এটা ডিফল্ট।

### ধাপ ২: Firestore চালু করা
1. বাম মেনু → **Build → Firestore Database** → **Create database**।
2. লোকেশন বাছুন (যেমন: `asia-south1`)।
3. **Start in production mode** বাছুন → **Enable**।
4. ⚠️ অবশ্যই **Native mode** হতে হবে (Datastore mode নয়) — ডিফল্টই Native।

### ধাপ ৩: সিকিউরিটি রুলস (শুধু মালিক পড়বে/লিখবে)
Firestore-এর **Rules** ট্যাবে এটি পেস্ট করুন:

```
rules_version = '2';
service cloud.firestore {
  match /databases/{database}/documents {
    // বট সার্ভার SDK (Admin) দিয়ে অ্যাক্সেস করে — রুলস বাইপাস করে।
    // ক্লায়েন্ট থেকে সরাসরি কিছু পড়া/লেখা বন্ধ রাখুন:
    match /{document=**} {
      allow read, write: if false;
    }
  }
}
```
(বট `firebase-admin` SDK দিয়ে চলে, তাই এই রুলস বটের কাজে বাধা দেবে না।)

### ধাপ ৪: serviceAccountKey.json ডাউনলোড
1. Firebase Console → ⚙️ **Project settings → Service accounts**।
2. **Python** সিলেক্ট করা থাকুক → **Generate new private key** → **Generate**।
3. একটি JSON ফাইল ডাউনলোড হবে। এটাকে প্রজেক্ট ফোল্ডারে রাখুন:
   ```
   futures_tg_bot/serviceAccountKey.json
   ```
4. ⚠️ এই ফাইল কখনো GitHub-এ কমিট করবেন না!

### ফ্রি টায়ার খরচ (উদ্বেগের কিছু নেই)
Spark ফ্রি: দিনে **৫০,০০০ রিড / ২০,০০০ রাইট**। বট লাইভ টিক মেমোরিতে রাখে — Firestore-এ লেখে শুধু স্টেট চেঞ্জ হলে (অর্ডার ফিল, SL/TP ক্লোজ, ফান্ডিং সেটেল, কনফিগ চেঞ্জ)। স্বাভাবিক ব্যবহারে দিনে ১০০–৩০০ রাইট — ফ্রি লিমিটের চেয়ে অনেক কম।

---

## 5. PC-তে চালানো

### Windows / Linux / macOS (সব একই)

```bash
# ১) প্রজেক্ট ফোল্ডারে যান
cd futures_tg_bot

# ২) ভার্চুয়াল এনভায়রনমেন্ট তৈরি + অ্যাক্টিভেট
python -m venv venv
# Windows:
venv\Scripts\activate
# Linux/macOS:
source venv/bin/activate

# ৩) ডিপেন্ডেন্সি ইনস্টল
pip install -r requirements.txt

# ৪) .env তৈরি
cp .env.example .env
# এখন .env এডিট করে টোকেন ও ইউজার আইডি বসান (নিচের উদাহরণ দেখুন)

# ৫) serviceAccountKey.json একই ফোল্ডারে রাখুন

# ৬) চালান!
python main.py
```

### `.env` উদাহরণ
```env
MODE=DEMO
TELEGRAM_BOT_TOKEN=1234567890:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw
ALLOWED_TELEGRAM_USER_ID=123456789
FIREBASE_CREDENTIALS_PATH=./serviceAccountKey.json
DEFAULT_SYMBOLS=ETHUSDT,BTCUSDT
TZ=Asia/Dhaka
```

চালু হলে কনসোলে দেখবেন:
```
... | INFO | store | Firestore client ready
... | INFO | mktdata | Bootstrap complete: ...
... | INFO | main | Bot is live (MODE=DEMO, symbols=ETHUSDT,BTCUSDT)
```
এবার Telegram-এ আপনার বটে গিয়ে `/start` দিন 🎉

### টেস্ট চালানো (ঐচ্ছিক)
```bash
pytest tests/ -v
```

---

## 6. Android Termux-এ চালানো

1. **Termux** ইনস্টল করুন (F-Droid থেকে — Play Store-এর পুরোনো ভার্সন নয়)।
2. Termux ওপেন করে:
   ```bash
   pkg update && pkg upgrade -y
   pkg install python git -y
   ```
3. প্রজেক্ট কপি করুন (যেমন `git clone` বা ফাইল ম্যানেজার দিয়ে):
   ```bash
   cd futures_tg_bot
   pip install -r requirements.txt
   ```
4. `.env` + `serviceAccountKey.json` সেট করুন (উপরের মতো)।
5. চালান:
   ```bash
   python main.py
   ```
6. 📌 ফোন স্লিপ হলে ইন্টারনেট বন্ধ হতে পারে:
   - Termux-এ `termux-wake-lock` চালান (Battery optimization off করুন)।
   - অথবা একটি সস্তা/ফ্রি VPS ব্যবহার করুন (নিচের সেকশন) — সবচেয়ে নির্ভরযোগ্য।

---

## 7. Oracle Cloud ফ্রি VPS

Oracle Cloud **Always Free** টায়ারে দেয় `VM.Standard.E2.1.Micro` (AMD, 1 OCPU / 1 GB RAM) — এই বটের জন্য যথেষ্ট।

### সার্ভার সেটআপ (Ubuntu 22.04)
```bash
sudo apt update && sudo apt upgrade -y
sudo apt install python3-venv python3-pip git -y

# প্রজেক্ট আনুন
git clone <your-repo-url> /opt/futures_tg_bot   # অথবা scp দিয়ে কপি করুন
cd /opt/futures_tg_bot
python3 -m venv venv
./venv/bin/pip install -r requirements.txt

# .env + serviceAccountKey.json সেট করুন
nano .env
nano serviceAccountKey.json   # JSON পেস্ট করুন
```

### systemd সার্ভিস (২৪/৭ অটো-রিস্টার্ট)
`/etc/systemd/system/futures-bot.service` ফাইল তৈরি করুন:
```ini
[Unit]
Description=Telegram Futures Paper Trading Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/opt/futures_tg_bot
ExecStart=/opt/futures_tg_bot/venv/bin/python /opt/futures_tg_bot/main.py
Restart=always
RestartSec=10
KillSignal=SIGTERM
TimeoutStopSec=30
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
```
চালু করুন:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now futures-bot
sudo systemctl status futures-bot        # চলছে কিনা দেখুন
sudo journalctl -u futures-bot -f        # লাইভ লগ
```
এখন সার্ভার রিবুট হলেও বট নিজে নিজে চালু হবে, আর Firestore থেকে সব স্টেট (পজিশন, অর্ডার, ব্যালেন্স) রিকভার হবে।

---

## 8. কমান্ড লিস্ট

### এন্ট্রি
| কমান্ড | উদাহরণ | ব্যাখ্যা |
|---|---|---|
| `/long` | `/long ETH 1451 sl 1460 tp1 1435 tp2 1422 risk 1 type limit` | LONG এন্ট্রি (কনফার্মেশন কার্ড আসবে) |
| `/short` | `/short ETH 1451 sl 1460 tp1 1435 tp2 1422 risk 1` | SHORT এন্ট্রি |
| `/oco` | `/oco ETH 1451 sl 1460 tp 1435,1422 \| 1470 sl 1480 tp 1485,1495` | দুই লেগের OCO — একটা ফিল হলে অন্যটা অটো-ক্যানসেল |

**type অপশন:**
- `limit` — Post-Only LIMIT (Maker ফি ০.০২%, স্লিপেজ নেই)। দাম এন্ট্রি ক্রস করা থাকলে রিজেক্ট করবে (বিনান্সের মতো)।
- `stop` — STOP_MARKET ব্রেকআউট/ব্রেকডাউন এন্ট্রি (Taker ফি ০.০৫% + স্লিপেজ)।
- `market` — সাথে সাথে এন্ট্রি (Taker + স্লিপেজ)।

**রেট নোট:** এন্ট্রি দাম কারেন্ট লাস্ট প্রাইসের দিক অনুযায়ী অটো LIMIT/STOP ঠিক হয় (শুধু /oco-তে); SL ও লিকুইডেশন চেক হয় **Mark Price** দিয়ে; TP চেক হয় Mark Price দিয়ে (কনফিগারযোগ্য)।

### ম্যানেজমেন্ট
| কমান্ড | কাজ |
|---|---|
| `/status` | লাইভ Last/Mark প্রাইস, ফান্ডিং রেট + কাউন্টডাউন, ওপেন পজিশন uPnL, লিকুইডেশন প্রাইস, ডেইলি PnL |
| `/orders` | সব ওপেন অর্ডার — প্রতিটার পাশে [❌ ক্যানসেল] বাটন |
| `/close ETH 50` | ৫০% মার্কেট ক্লোজ (১০০ দিলে ফুল ক্লোজ, কনফার্মেশন সহ) |
| `/be ETH` | SL → ফি-অ্যাডজাস্টেড ব্রেক-ইভেন |
| `/history 10` | শেষ ১০ ট্রেড + উইনরেট, ফি, ফান্ডিং, গড় R |
| `/balance 20` | ওয়ালেট ব্যালেন্স সেট |
| `/risk 1` | ডিফল্ট রিস্ক % সেট |
| `/maxloss 2` | ডেইলি ম্যাক্স লস % সেট |
| `/lev 5` | লিভারেজ ১–২০x সেট |
| `/pause` `/resume` | নতুন এন্ট্রি বন্ধ/চালু (চলমান SL/TP সুরক্ষা থেকে যায়!) |
| `/reset_daily` | ডেইলি লক আনলক (কনফার্মেশন সহ) |

### অটোমেটিক যা যা হয়
- 📋 প্রতিটি অর্ডারের আগে **কনফার্মেশন কার্ড** (Qty, নোশনাল, মার্জিন, ম্যাক্স লস, R:R, লিকুইডেশন প্রাইস, ওয়ার্নিং) — ৬০ সেকেন্ডে কনফার্ম না করলে অটো-ক্যানসেল।
- 🎯 TP1 হিট → ৫০% পার্শিয়াল ক্লোজ + **অটো ব্রেক-ইভেন** (SL এন্ট্রি ± ০.১% — রাউন্ড-ট্রিপ ফি কভার করে)।
- ⏰ প্রতি ৮ ঘণ্টায় (00:00 / 08:00 / 16:00 UTC) **ফান্ডিং ফি** সেটেল।
- 🚨 ডেইলি লস লিমিট ছুঁলে **নতুন এন্ট্রি লক** (অ্যান্টি-টিল্ট) — পরের UTC দিনে অটো রিসেট।
- 📈 প্রতিদিন **00:02 UTC (বাংলাদেশ সময় সকাল ৬:০২)** — ডেইলি রিপোর্ট।
- 🔌 ইন্টারনেট/WS ডিসকানেক্ট ৬০ সেকেন্ডের বেশি হলে টেলিগ্রাম অ্যালার্ট।

---

## 9. ডেমো → টেস্টনেট → লাইভ

**বর্তমান স্টেপ (DEMO):** সব সিমুলেটেড, কোনো key লাগে না। আগে অন্তত ২–৪ সপ্তাহ ডেমোতে আপনার স্ট্র্যাটেজি ভেরিফাই করুন।

**পরের স্টেপ (Binance Futures TESTNET — এখনো ফ্রি):**
1. https://testnet.binancefuture.com এ রেজিস্টার করুন।
2. Testnet API key তৈরি করুন।
3. `broker_binance_stub.py` ফাইলের ডকস্ট্রিং-এ পুরো রোডম্যাপ আছে — কোন এন্ডপয়েন্ট ইমপ্লিমেন্ট করতে হবে (POST /fapi/v1/order, user-data stream ইত্যাদি)।

**শেষ স্টেপ (LIVE):**
1. `main.py`-এ `BinanceLiveBroker` ইনস্ট্যানশিয়েট করুন, `.env`-এ `MODE=LIVE` করুন।
2. ⚠️ **নিয়ম:** API key-তে **withdrawal permission কখনোই চালু করবেন না** — শুধু Futures Trading enable রাখুন।
3. খুব ছোট সাইজ দিয়ে শুরু করুন (যেমন wallet 50 USDT, risk 0.5%)।

---

## 10. গুরুত্বপূর্ণ নোট

- 🧪 এটা একটি **পেপার ট্রেডিং সিমুলেটর** — এডুকেশনাল পারপাস। রিয়েল মার্কেটে ১০০% একই ফিল নাও পেতে পারেন (ল্যাটেন্সি, অর্ডারবুক ডেপথ ইত্যাদি)।
- 🔑 `serviceAccountKey.json`, `TELEGRAM_BOT_TOKEN` কখনো শেয়ার/কমিট করবেন না। `.gitignore`-এ এগুলো রাখা আছে কিনা চেক করুন।
- 💾 বট ক্র্যাশ/রিস্টার্ট হলে Firestore থেকে সব স্টেট অটো-রিকভার হয় — কিছু হারায় না। স্টেল PENDING_CONFIRM অর্ডার রিস্টার্টে অটো-ক্যানসেল হয়।
- 🕐 সব হিসাব UTC-তে (ডেইলি স্ট্যাট, ফান্ডিং)। বাংলাদেশ সময় = UTC+6।
- 🧯 ডেইলি লস লিমিট (ডিফল্ট ২%) এই বটের সবচেয়ে দরকারি ফিচার — টিল্ট ট্রেডিং থেকে বাঁচায়। এটা বাড়াতে তাড়াহুড়ো করবেন না।
- 📚 শেখার জন্য `/history` নিয়মিত দেখুন — উইনরেট, গড় R, ফি ও ফান্ডিং খরচ বুঝতে পারবেন।

**হ্যাপি (পেপার) ট্রেডিং! 📈**
