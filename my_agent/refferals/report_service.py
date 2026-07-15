from my_agent.refferals.pdf_service import generate_referral_statement_pdf
from my_agent.http_client import get_http_client
from my_agent.auth.supabase_client import SUPABASE_URL, SUPABASE_KEY
import os


def _admin_headers() -> dict:
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
    }


async def generate_monthly_referral_report(year: int, month: int) -> list[dict]:
    client = get_http_client()
    res = await client.post(
        f"{SUPABASE_URL}/rest/v1/rpc/get_monthly_referral_report",
        json={"p_year": year, "p_month": month},
        headers=_admin_headers(),
    )
    if res.status_code != 200:
        return []
    return res.json()


async def generate_statement_for_teacher(
    referral_code: str, year: int, month: int, output_dir: str
) -> str | None:
    report = await generate_monthly_referral_report(year, month)

    row = next((r for r in report if r["referral_code"] == referral_code), None)
    if row is None:
        print(f"No paying referrals for {referral_code} in {year}-{month:02d}")
        return None

    pdf_bytes = generate_referral_statement_pdf(
        teacher_name=row["teacher_name"],
        referral_code=row["referral_code"],
        phone=row["phone"],
        year=year,
        month=month,
        paying_referrals=row["paying_referrals"],
        amount_owed_kes=row["amount_owed_kes"],
    )

    os.makedirs(output_dir, exist_ok=True)
    filename = f"{referral_code}_{year}-{month:02d}.pdf"
    path = os.path.join(output_dir, filename)
    with open(path, "wb") as f:
        f.write(pdf_bytes)

    return path