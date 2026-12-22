# PoE2 Build Advisor

Second-screen advisor for Path of Exile 2: skill pairings, support gems, DPS what-if and next passive nodes, using Path of Building 2's calculation engine and Claude Code for explanations.

Status: v1 ready. Design: [docs/2026-12-22-poe2-advisor-design.md](docs/2026-12-22-poe2-advisor-design.md).

## วิธีใช้งาน

ต้องมี: Windows, Python 3.11 ขึ้นไป, Path of Building 2 (PoE2) เวอร์ชัน 0.27.0 ขึ้นไป และ Claude Code (`claude`) ถ้าอยากได้คำอธิบาย

ติดตั้งครั้งแรก (ในโฟลเดอร์โปรเจกต์):

```
python -m venv .venv
.venv\Scripts\python -m pip install -e .
```

เปิดใช้งาน:

1. ดับเบิลคลิก `start.bat` (หรือรัน `.venv\Scripts\python -m poe2_advisor`)
2. เบราว์เซอร์จะเปิด `http://127.0.0.1:8765` เอง — ลากไปไว้จอที่สอง
3. เปิด PoB2 แล้ว import ตัวละคร หน้าจอจะอัปเดตเองทุกครั้งที่ไฟล์ตัวละครเปลี่ยน
4. ครั้งแรกใช้เวลาประมาณ 1 นาที (เตรียมไฟล์ engine ต้องต่ออินเทอร์เน็ต) ครั้งต่อไปเร็วขึ้น

บนหน้าจอ:

- คลิกชื่อสกิลทางซ้ายเพื่อเลือกสกิลหลัก
- ปุ่ม `บอสเนื้อเรื่อง` / `เคลียร์ม็อบ` สลับ preset การคำนวณ
- เลือกบิลด์ใน `Builds` ของ PoB2 แทนตัวละครได้ที่ช่อง "แหล่งข้อมูล"
- ปุ่ม `เฉลยเลย` ไฮไลต์ตัวเลือกที่ดีที่สุดของแต่ละการ์ด
- ตัวเลขใช้เทียบ ไม่ใช่ค่าจริง 100%

ตัวเลือกเพิ่มเติม: `--no-browser` หรือตั้ง `POE2_ADVISOR_NO_BROWSER=1` เพื่อไม่ให้เปิดเบราว์เซอร์เอง ตั้งค่าอื่น (เช่น `port`) ได้ที่ `%LOCALAPPDATA%\poe2-advisor\config.json`

เซิร์ฟเวอร์ฟังแค่ `127.0.0.1` เท่านั้น ไม่เปิดให้เครื่องอื่นในเครือข่ายเข้าถึง
