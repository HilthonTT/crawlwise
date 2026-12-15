# Crawl politely

Read a site's terms and `robots.txt`, prefer its official API when it has one, keep your request
rate low, and don't collect personal data you have no right to. You are responsible for following
the laws where you live. Keep `RobotsTxtMiddleware` and `AutoThrottleMiddleware` on, and set an
honest `user_agent` with a way to contact you (otakrawl's default names itself, but only you can
say who runs the crawl). While you develop a spider, `cache_dir` keeps you from fetching the
same pages again and again.
