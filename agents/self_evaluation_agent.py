import time
from typing import Any, Dict

from agents.telegram_agent import telegram_agent
from core.config import settings
from core.database import db


class SelfEvaluationAgent:
    """Independent 24h signal-silence explainer and strategy safety reviewer.

    It never weakens entry rules or promotes a watch-only observation to a signal.
    Its job is to diagnose production decisions, report them to Telegram, and keep
    strategy research separate from live execution.
    """

    agent_id = "self_evaluation"
    agent_name_fa = "ایجنت خودارزیابی عملکرد و سکوت سیگنال"
    SILENCE_SEC = 24 * 3600
    REPORT_INTERVAL_SEC = 24 * 3600

    REASON_LABELS = {
        "performance_breaker": "مدارشکن عملکرد نسخه",
        "ma20_60": "ناهم‌راستایی MA20/MA60 در 15m و 5m",
        "htf_4h": "عدم تأیید روند 4H",
        "structural_rr": "نبود هدف ساختاری با R:R معتبر",
        "chase": "تعقیب قیمت / فاصله زیاد از کندل تأییدشده",
        "neutral": "خروجی خنثی ایجنت‌ها",
        "low_raw_score": "امتیاز خام کمتر از حد ورود",
        "agent_or_other": "وتوی ایجنت یا علت دیگر",
    }

    @staticmethod
    def _duration_fa(seconds: int | None) -> str:
        if seconds is None:
            return "از ابتدای ثبت داده، سیگنال تحویلی ثبت نشده"
        hours = max(0, int(seconds)) // 3600
        minutes = (max(0, int(seconds)) % 3600) // 60
        return f"{hours} ساعت و {minutes} دقیقه"

    def build_report(self, diag: Dict[str, Any]) -> str:
        reasons = [(k, v) for k, v in diag["reasons"].items() if v > 0]
        reasons.sort(key=lambda item: item[1], reverse=True)
        observations = max(1, int(diag["observations"]))
        complete = int(diag["complete_agent_observations"])
        completeness = complete / observations * 100.0

        lines = [
            "🧪🛡 <b>گزارش خودارزیابی: چرا بیش از ۲۴ ساعت سیگنال نداریم؟</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            f"⏳ <b>مدت سکوت سیگنال تحلیل بازار:</b> <code>{self._duration_fa(diag['silence_sec'])}</code>",
            f"📡 <b>عملکرد موتور در ۲۴ ساعت:</b> <code>{diag['scan_batches']} اسکن</code> | <code>{diag['observations']} تحلیل ارز</code>",
            f"🧩 <b>کامل‌بودن خروجی ۸ ایجنت:</b> <code>{complete}/{diag['observations']} ({completeness:.1f}٪)</code>",
            "",
            "🚧 <b>علت‌های رد یا عدم تشکیل سیگنال:</b>",
        ]
        if reasons:
            for key, count in reasons[:7]:
                pct = count / observations * 100.0
                lines.append(f"• {self.REASON_LABELS[key]}: <code>{count}</code> مشاهده (<code>{pct:.1f}٪</code>)")
        else:
            lines.append("• علت ثبت‌شده‌ای یافت نشد؛ این وضعیت به‌عنوان نقص داده نیازمند بررسی است.")

        candidates = diag.get("top_candidates") or []
        if candidates:
            lines.extend(["", "👀 <b>نزدیک‌ترین ستاپ‌های خام (سیگنال ورود نیستند):</b>"])
            for c in candidates[:3]:
                lines.append(
                    f"• #{c['symbol']} {c['direction']} | همگرایی خام <code>{c['confidence']:.1f}</code> | "
                    f"R:R <code>1:{c['rr']:.2f}</code> | مانع فعال <code>{c['blockers']}</code>"
                )

        breaker_count = int(diag["reasons"].get("performance_breaker", 0))
        if breaker_count:
            verdict = (
                "🛑 <b>جمع‌بندی:</b> فرصت خام پیدا شده، اما مدارشکن به علت عملکرد منفی نسخه، "
                "ارسال سیگنال اجرایی را متوقف کرده است؛ مشکل از خاموشی اسکن یا تلگرام نیست."
            )
        elif completeness < 99.0:
            verdict = "⚠️ <b>جمع‌بندی:</b> بخشی از خروجی ایجنت‌ها ناقص است و باید به‌عنوان نقص فنی بررسی شود."
        else:
            verdict = "✅ <b>جمع‌بندی:</b> موتور فعال است، اما هیچ ستاپی همه شروط ورود و ریسک را هم‌زمان پاس نکرده است."
        lines.extend([
            "",
            verdict,
            "📚 <b>سیاست بهبود:</b> معیار جدید ابتدا در حالت Shadow و Walk-forward ارزیابی می‌شود؛ ایجنت اجازه ندارد برای افزایش تعداد پیام، فیلتر زنده را خودسرانه ضعیف کند.",
            "━━━━━━━━━━━━━━━━━━━━",
        ])
        return "\n".join(lines)

    async def evaluate_and_report_if_needed(self) -> Dict[str, Any]:
        diag = db.get_signal_silence_diagnostics(
            hours=24,
            min_confidence=float(settings.get("MIN_CONFIDENCE_SCORE", 60.0)),
        )
        silence = diag.get("silence_sec")
        now = int(time.time())
        report_due = (
            (silence is None or silence >= self.SILENCE_SEC)
            and now - int(diag.get("last_report_ts") or 0) >= self.REPORT_INTERVAL_SEC
        )
        if not report_due or not settings.get("TELEGRAM_AUTO_SEND", True):
            return {"reported": False, "diagnostics": diag}

        result = await telegram_agent.send_html_message(
            self.build_report(diag),
            msg_type="SELF_EVALUATION_24H",
        )
        return {"reported": bool(result.get("ok")), "delivery": result, "diagnostics": diag}


self_evaluation_agent = SelfEvaluationAgent()
