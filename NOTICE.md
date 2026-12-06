# Third-party notices

Researched before building (GitHub, Dec 2026). Code reuse is limited to permissively licensed projects:

| Project | License | Used for |
|---|---|---|
| [rofldark/kleinanzeigen-radar](https://github.com/rofldark/kleinanzeigen-radar) | MIT, © 2026 rofldark | Kleinanzeigen result-card regexes and search-URL scheme (`app/sources/kleinanzeigen.py`, adapted) |
| [sinhos/RicardoScraperBot](https://github.com/sinhos/RicardoScraperBot) | no license | *Idea only*: Tutti exposes results in `__NEXT_DATA__` → `listings.edges[].node`. Reimplemented from scratch, no code copied. |
| [metimol/Keigen](https://github.com/metimol/Keigen) | MIT | Reviewed (Kleinanzeigen mobile API + AI filtering); not used – needs rotating app credentials. |
| [jez500/pricebuddy](https://github.com/jez500/pricebuddy), [dgtlmoon/changedetection.io](https://github.com/dgtlmoon/changedetection.io) | GPL-3.0 / Apache-2.0 | Found as mature alternatives (generic self-hosted price/change trackers). Not used, no code copied. |

MIT License text (kleinanzeigen-radar):

> Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
> documentation files (the "Software"), to deal in the Software without restriction, including without limitation
> the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to
> permit persons to whom the Software is furnished to do so, subject to the following conditions: The above copyright
> notice and this permission notice shall be included in all copies or substantial portions of the Software.
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.
