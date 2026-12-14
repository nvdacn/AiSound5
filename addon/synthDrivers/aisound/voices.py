"""Native voice identifiers and their language tags."""

VOICE_IDS = {
	"BabyXu": 55,
	"DaLong": 56,
	"DonaldDuck": 54,
	"DuoXu": 52,
	"JiuXu": 51,
	"XiaoFeng": 4,
	"XiaoMei": 15,
	"XiaoPing": 53,
	"YanPing": 3,
	"Catherine": 20,
}
VOICE_LANGUAGES = {
	name: "en_US" if name == "Catherine" else "zh_HK" if name in ("DaLong", "XiaoMei") else "zh_CN"
	for name in VOICE_IDS
}
