# คู่มือตั้งค่า iOS Shortcut + Google Apps Script (บันทึกสลิปอัตโนมัติจาก iPhone)

รองรับทั้ง **กสิกร (K PLUS)**, **ทรูมันนี่ วอเลท (TrueMoney Wallet)** และธนาคารอื่น ๆ — ฟรี 100% ไม่ต้องมีเซิร์ฟเวอร์เพิ่ม

---

## ส่วนที่ 1: ติดตั้งสคริปต์ใน Google Sheets (ทำครั้งเดียว ~3 นาที)

1. เปิดไฟล์ **Google Sheets** ที่เว็บ Money Manager Pro ใช้อยู่
2. กดเมนูด้านบน **Extensions (ส่วนขยาย) → Apps Script**
3. ลบโค้ดเดิมออกทั้งหมด แล้วคัดลอกโค้ดทั้งหมดจากไฟล์ `ios_shortcut/Code.gs` มาวางแทน → กด **Save (Ctrl+S)**
4. ตั้งค่าคีย์ลับ (ไม่ให้รั่วในโค้ด):
   - กดไอคอนรูปเฟือง **Project Settings (การตั้งค่าโปรเจกต์)** ด้านซ้าย
   - เลื่อนลงไปที่ **Script Properties** → กด **Add script property** เพิ่ม 6 ค่านี้:
     | Property | ค่าที่ใส่ |
     |---|---|
     | `API_TOKEN` | ตั้งรหัสลับเองอะไรก็ได้ เช่น `mmpro-2026-secret` (เอาไว้ใส่ใน iPhone) |
     | `GEMINI_API_KEY` | คีย์ Gemini API เดียวกับใน Streamlit Secrets |
     | `GEMINI_MODEL` | `gemini-3.5-flash-lite` |
     | `CLOUDINARY_CLOUD_NAME` | `cloud_name` จาก Streamlit Secrets |
     | `CLOUDINARY_API_KEY` | `api_key` จาก Streamlit Secrets |
     | `CLOUDINARY_API_SECRET` | `api_secret` จาก Streamlit Secrets |
   - กด **Save script properties**
5. Deploy เป็น Web App:
   - กดปุ่มสีน้ำเงิน **Deploy → New deployment**
   - กดไอคอนเฟืองข้าง Select type → เลือก **Web app**
   - **Execute as:** `Me`
   - **Who has access:** `Anyone` *(ไม่ต้องห่วงเรื่องความปลอดภัย เพราะโค้ดเช็ก `API_TOKEN` ทุกครั้ง)*
   - กด **Deploy** → กด **Authorize access** ยืนยันบัญชี Google ของคุณ
   - คัดลอก **Web app URL** (ลงท้ายด้วย `/exec`) เก็บไว้ใช้ในส่วนที่ 2

---

## ส่วนที่ 2: สร้าง Shortcut บน iPhone (~2 นาที)

เปิดแอป **Shortcuts (คำสั่งลัด)** บน iPhone → กด **+** สร้างใหม่ ตั้งชื่อว่า **`💰 บันทึกสลิป`**:

1. แตะปุ่ม **(i)** ด้านล่าง → เปิด **`Show in Share Sheet` (แสดงในแผ่นงานการแชร์)** → แตะ Done
2. ที่บรรทัดบนสุด `Receive Any input from Share Sheet` → แตะ `Any` เลือกเฉพาะ **`Images`**
3. เพิ่ม Action ต่อไปนี้เรียงตามลำดับ:
   - **Action 1: `Resize Image`**
     - ใส่ `Shortcut Input` → Width = `1200` (Height = Auto) *(ช่วยให้ส่งเร็วมากบน 4G/5G)*
   - **Action 2: `Convert Image`**
     - แปลง `Resized Image` เป็น `JPEG` (Quality ~80%)
   - **Action 3: `Base64 Encode`**
     - Encode `Converted Image` → แตะลูกศรขยาย เลือก Line Breaks = **`None`**
   - **Action 4: `Choose from Menu`** (Prompt: `เลือกประเภทรายการ`) เพิ่ม 5 ตัวเลือก:
     - `💚 เข้า · FC Mobile + โยก (+40)` → ใส่ Action `Text` พิมพ์ `in_fc_yok`
     - `💚 เข้า · FC Mobile (ไม่โยก)` → ใส่ Action `Text` พิมพ์ `in_fc`
     - `💚 เข้า · eFootball` → ใส่ Action `Text` พิมพ์ `in_ef`
     - `❤️ สลิปเงินออก (ปิดยอดรอโอน)` → ใส่ Action `Text` พิมพ์ `out_latest`
     - `📺 เช่าจอดูบอล` → ใส่ Action `Text` พิมพ์ `in_rental`
   - **Action 5: `Get Contents of URL`** (วางต่อท้าย `End Menu`)
     - **URL:** วาง Web app URL (`.../exec`) จากส่วนที่ 1
     - **Method:** `POST`
     - **Request Body:** `JSON` เพิ่ม 4 Fields (Type = Text ทั้งหมด):
       - `token` = ค่า `API_TOKEN` ที่ตั้งไว้
       - `action` = `Menu Result`
       - `image_base64` = `Base64 Encoded`
       - `mime_type` = `image/jpeg`
   - **Action 6: `Get Dictionary Value`**
     - Key = `message` จาก `Contents of URL`
   - **Action 7: `Show Notification`**
     - ข้อความ = `Dictionary Value` (Title = `Money Manager Pro`)

---

## วิธีใช้งานจริง
- **เวลามีเงินเข้า (กสิกร / วอเลท):** กดแชร์รูปสลิป → แตะ **`💰 บันทึกสลิป`** → แตะ **`💚 เข้า · FC Mobile + โยก (+40)`** → iPhone เด้งแจ้งเตือน *"บันทึก #108 เข้า 600฿ (กสิกร) — ต้องโอนออก 500฿"* ทันที!
- **เวลาโอนเงินออกเสร็จ (กสิกร / วอเลท):** กดแชร์รูปสลิปโอนออก → แตะ **`💰 บันทึกสลิป`** → แตะ **`❤️ สลิปเงินออก (ปิดยอดรอโอน)`** → ระบบปิดยอดรายการล่าสุด + แนบสลิปออก + เปลี่ยนสถานะเป็น `"โอนแล้ว"` ให้อัตโนมัติ!
