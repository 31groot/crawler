Contrails - Internship Assignment
Build a crawler that takes a Facebook URL and downloads all publicly available data from the profile behind it.
The task
Input: a Facebook URL. It will be one of two kinds:
Profile link: crawl that profile.
Video link: find the profile that posted the video, then crawl that profile.
Output: everything the crawler can retrieve from the profile. At a minimum, aim for:
Profile details: name, bio, About section, profile and cover photos, follower and friend counts
Every post: text, images, videos, timestamp, and reaction, comment and share counts
Videos and reels, with their metadata
Anything else you can capture is a bonus.
Profiles to crawl
For each link, crawl the complete profile, not only the Reels tab it points to. Capture as much data as possible: more coverage is better.
https://www.facebook.com/TinyTrouble3/reels/
https://www.facebook.com/digitalsophiaaa/reels/
https://www.facebook.com/profile.php?id=61596767847159&sk=reels_tab
https://www.facebook.com/Alexander.Blake5p/reels/
https://www.facebook.com/profile.php?id=61596822062123&sk=reels_tab
https://www.facebook.com/alexnazarovfilm/reels/
https://www.facebook.com/profile.php?id=100046911284829&sk=reels_tab
https://www.facebook.com/profile.php?id=61595419017309&sk=reels_tab
What we're evaluating
Staying undetected. Facebook restricts or suspends accounts that behave like bots. Your crawler should avoid this, for example through rate limiting, realistic browsing behaviour and careful session handling.
Complete coverage. The crawler should scroll to the very end of the profile. Long feeds often time out or stop loading partway. Detect this, recover, and resume from where it stopped instead of starting over.
Scalability. The design should work for one profile or thousands, and for a handful of posts or tens of thousands. Describe in your README how you would scale it.
Deliverables
Code: a repository with a README that covers setup, how to run it, key design decisions and known limitations.
Crawled data: the full output for every profile listed above, in a structured format (JSON metadata alongside the downloaded media).
Demo: a screen recording of no more than 5 minutes that shows the crawler running end to end on one profile.
Deadline
Thursday, @Today, end of day IST.
FAQ
Which language and tools can I use?
Any. Playwright, Selenium, raw HTTP requests and anything else are all fine. Explain your choice in the README.
Can I use a paid scraping API or a ready-made Facebook scraper?
No. We want to see a crawler you built. Open-source libraries are fine.
What if I can't get everything?
Submit what you have. In the README, document what's missing and why. A partial result with a clear explanation is better than a late submission.
