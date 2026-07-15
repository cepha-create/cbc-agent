"""
Generate a referral payout statement PDF for one teacher.

USAGE:
    Edit the three values below (REFERRAL_CODE, YEAR, MONTH), then run this
    file directly in VS Code (Run Python File), or from a terminal:

        python generate_statement.py

    The PDF will be written to ./statements/<code>_<year>-<month>.pdf
"""

import asyncio

# ── EDIT THESE THREE VALUES ────────────────────────────────────────────────
REFERRAL_CODE = "MRSMWANGI2026"
YEAR = 2026
MONTH = 7
# ────────────────────────────────────────────────────────────────────────────

OUTPUT_DIR = "./statements"


async def main():
    # Imports done inside main() so they run after the event loop / app
    # context is available, matching how the rest of the backend expects
    # these modules to be used (same pattern as your other startup code).
    from my_agent.auth.supabase_client import init_async_client
    from my_agent.http_client import init_http_client, close_http_client
    from my_agent.refferals.report_service import generate_statement_for_teacher

    # These normally get initialized in main.py's lifespan on server
    # startup. Since this script runs standalone (outside the running
    # server), we initialize them here so the DB/HTTP calls work.
    await init_async_client()
    await init_http_client()

    try:
        path = await generate_statement_for_teacher(
            referral_code=REFERRAL_CODE,
            year=YEAR,
            month=MONTH,
            output_dir=OUTPUT_DIR,
        )

        if path is None:
            print(
                f"⚠️  No paying referrals found for '{REFERRAL_CODE}' "
                f"in {YEAR}-{MONTH:02d}. No PDF was generated."
            )
        else:
            print(f"✅ Statement generated: {path}")

    finally:
        await close_http_client()


if __name__ == "__main__":
    asyncio.run(main())