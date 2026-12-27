# MP3 Tag Editor

Desktop app สำหรับจัดการ MP3 metadata บน Windows ด้วย Python + GUI โดยใช้ `customtkinter` สำหรับหน้าตาแอป และ `mutagen` สำหรับอ่าน/เขียน ID3 tags

## Features
- โหลดไฟล์ MP3 แบบ recursive จากโฟลเดอร์และ subfolder ทั้งหมด
- แสดงรายการไฟล์แบบ tree พร้อม folder checkbox และยุบ/ขยายโฟลเดอร์ได้
- แก้ไข tag หลัก:
  - `Title`
  - `Artist`
  - `Album`
  - `Year`
  - `Track`
  - `Genre`
- `Fill Title from Filename` สำหรับดึงชื่อไฟล์มาใส่ title
- รองรับ cover art (`APIC`)
  - preview รูปปกปัจจุบัน
  - เลือก `JPG/PNG`
  - apply/remove กับหลายไฟล์
- รองรับ rename ชื่อไฟล์ MP3
- งานหลายไฟล์ (Save, Fill Title, ใส่/ลบปก) แสดงความคืบหน้าในแถบสถานะ และกด `Cancel` ได้
- dark/light mode
- confirm popup แบบธีมเดียวกับแอป

## Important Save Behavior
- การแก้ไขแต่ละไฟล์ถูกเก็บเป็น draft แยกกันในแอป
- ตอนกด `Save Selected Files` ระบบจะบันทึกข้อมูลของแต่ละไฟล์ตาม draft ของไฟล์นั้น
- จะไม่เอาค่าที่โชว์อยู่บนหน้าจอไปทับทุกไฟล์แบบ broadcast
- ไฟล์ที่ tag ไม่เปลี่ยนจะไม่ถูกเขียนซ้ำ วันที่แก้ไขของไฟล์จึงคงเดิม
- ไฟล์เก่าที่ tag ยังไม่ใช่ UTF-8 จะถูกเขียนใหม่หนึ่งครั้งตอน Save ครั้งแรก แม้ไม่ได้แก้อะไร
- ถ้าปิดหน้าต่างระหว่างบันทึก แอปจะเขียนไฟล์ที่กำลังเขียนอยู่ให้จบก่อนปิด ส่วนไฟล์ที่ยังไม่ถึงคิวจะไม่ถูกบันทึก
- ลบข้อความในช่องแล้ว Save จะไม่ลบ tag เดิมในไฟล์

## Requirements
- Python 3.10+ แนะนำบน Windows

ติดตั้ง dependencies:

```bash
pip install -r requirements.txt
```

## Run

```bash
python main.py
```

## Tests

```bash
python -m unittest tests.test_tag_utils tests.test_tree_index
```

ครอบคลุม `tag_utils.py` และโมเดลของ tree ใช้เวลาราว 20 วินาที ไม่เปิดหน้าต่าง ส่วนหน้าจอต้องเปิดแอปตรวจเอง

## Build EXE

```bat
build.bat
```

ได้โฟลเดอร์ `dist/MP3TagEditor/` ซึ่งต้องแจกทั้งโฟลเดอร์ ไม่ใช่เฉพาะไฟล์ EXE

```bat
build.bat onefile
```

ได้ไฟล์เดียวที่ `dist/MP3TagEditor.exe` แต่เปิดช้ากว่าราว 2 วินาที เพราะต้องแตกไฟล์ทุกครั้งที่เปิด

หรือรัน PyInstaller ตรง:

```bash
pyinstaller --noconfirm --onedir --windowed --name=MP3TagEditor main.py
```

## Project Structure

```text
MP3TagEditor/
├── main.py
├── tag_utils.py
├── requirements.txt
├── build.bat
├── tests/
├── bench/
├── README.md
├── AI-HANDOFF.md
├── CLAUDE.md
└── PERF-PLAN.md
```

## Main Files
- `main.py`
  - UI
  - folder tree
  - per-file drafts
  - rename / cover / save flow
- `tag_utils.py`
  - recursive MP3 scanning
  - ID3 read/write helpers
  - cover art helpers
  - rename helper
- `tests/`
  - unit tests ของ `tag_utils.py` และโมเดลของ tree
- `bench/`
  - สคริปต์สร้างคลังเพลงจำลองและวัดความเร็ว
- `PERF-PLAN.md`
  - ผลวัดและเหตุผลของการออกแบบด้านประสิทธิภาพ
- `AI-HANDOFF.md`
  - บันทึกพฤติกรรมสำคัญสำหรับ AI หรือคนที่มารับช่วงต่อ

## Notes
- รองรับชื่อไฟล์และ tag ภาษาไทย
- cover art ใช้ ID3 frame ชนิด `APIC`
- ถ้าไฟล์ยังไม่มี ID3 tag ระบบสามารถสร้างให้ได้

## Handoff
ถ้าจะให้ AI ตัวอื่นทำงานต่อ แนะนำให้อ่าน `AI-HANDOFF.md` ควบคู่กับไฟล์นี้ก่อน เพื่อเข้าใจ logic สำคัญ โดยเฉพาะเรื่อง per-file drafts และ workflow การ save
