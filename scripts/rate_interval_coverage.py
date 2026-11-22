"""Known-truth coverage of the 95% interval of a constant per-interval ending probability.

Each comet is at risk for a geometric number of intervals and ends with probability p in each
(the discrete constant hazard the rate assumes); a share of comets is censored (leaves the field or
the movie ends) at a uniform interval. k endings in n intervals at risk. Compares the Poisson
count interval mapped through -ln(1 - c/n) (mtrack before) with the exact binomial (Clopper-Pearson).
"""
import numpy as np
from scipy.stats import beta, chi2
rng = np.random.default_rng(7)
R = 4000
print("p_true comets censor | poisson: coverage, no-upper-end share | binomial: coverage, no-upper-end share")
for p in (0.05, 0.12, 0.3, 0.5, 0.8):
    for m in (24, 30, 100, 1000):
        for cens in (0.0, 0.3):
            cov_p = cov_b = none_p = none_b = 0
            for _ in range(R):
                life = rng.geometric(p, m)            # intervals until the ending
                stop = np.where(rng.random(m) < cens, rng.integers(1, 40, m), 10**9)
                ended = life <= stop
                n = int(np.minimum(life, stop).sum()); k = int(ended.sum())
                hi_c = chi2.ppf(0.975, 2 * k + 2) / 2; lo_c = 0 if k == 0 else chi2.ppf(0.025, 2 * k) / 2
                if hi_c >= n: none_p += 1
                elif lo_c / n <= p <= hi_c / n: cov_p += 1
                lo_b = 0 if k == 0 else beta.ppf(0.025, k, n - k + 1)
                hi_b = 1 if k == n else beta.ppf(0.975, k + 1, n - k)
                if k == n: none_b += 1
                elif lo_b <= p <= hi_b: cov_b += 1
            print(f"{p:5.2f} {m:5d} {cens:4.1f} | {cov_p/R:.3f} {none_p/R:.3f} | {cov_b/R:.3f} {none_b/R:.3f}")
