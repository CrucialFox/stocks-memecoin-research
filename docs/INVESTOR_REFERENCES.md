# Investor and research references

These are used as **hypotheses to test, not proof**. Bibliographic details were checked against public
catalog records on 2026-11-21 (EconPapers/RePEc, berkshirehathaway.com). Full texts behind paywalls
were not re-read, so only the core claim of each work is summarized.

| Idea used in the tool | Source | How it appears here | Status |
|---|---|---|---|
| Momentum: past 3–12-month winners kept outperforming losers over the following 3–12 months (US, 1965–1989) | Jegadeesh & Titman, "Returns to Buying Winners and Selling Losers: Implications for Stock Market Efficiency", *Journal of Finance* 48(1), 65–91, 1993 ([EconPapers](https://econpapers.repec.org/RePEc:bla:jfinan:v:48:y:1993:i:1:p:65-91)) | 12-1 momentum factor (medium and long) and the momentum baseline in stock backtests | Tested as a baseline only; the 2026-11-21 run is survivorship-biased |
| Simple financial-statement signals (profitability, leverage, efficiency) separate winners from losers among value stocks | Piotroski, "Value Investing: The Use of Historical Financial Statement Information to Separate Winners from Losers", *Journal of Accounting Research* 38, 1–41, 2000 ([EconPapers](https://econpapers.repec.org/RePEc:bla:joares:v:38:y:2000:i::p:1-41)) | Inspiration for margin, FCF, leverage and dilution factors (not the F-score itself) | Untested here unless backtests run with `--fundamentals` on a survivorship-free universe |
| Prices keep drifting after earnings surprises (post-earnings-announcement drift) | Bernard & Thomas, "Post-Earnings-Announcement Drift: Delayed Price Response or Risk Premium?", *Journal of Accounting Research* 27, 1–36, 1989 ([EconPapers](https://econpapers.repec.org/RePEc:bla:joares:v:27:y:1989:i::p:1-36)) | Short-term "post-earnings reaction" factor (weight 0.05) | Not backtested (filing-date reaction is not reconstructed historically) |
| Stay within your circle of competence | Warren Buffett, Berkshire Hathaway shareholder letters, 1996 letter ([berkshirehathaway.com](https://www.berkshirehathaway.com/letters/1996.html)); paraphrased, so check the original wording | Not a factor. It is a reminder that scores cannot replace understanding the business; filings are linked for that reason | Qualitative; not testable by this tool |

Track-record claims about named investors are **not** used anywhere in the tool.
