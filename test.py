import uiautomator2 as u2
# Otomatis menyambung ke HP yang sudah berstatus "device" di `adb devices`
d = u2.connect()
print("Berhasil konek! Info layar:")
print(d.info)