/**
 * World Population Analyzer - C++ Core Engine
 * Population analytics, algorithms, and prediction system
 * Compiled as Python C Extension (replaces pybind11 - uses CPython API directly)
 */

#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <cmath>
#include <vector>
#include <map>
#include <string>
#include <algorithm>
#include <numeric>
#include <stdexcept>
#include <sstream>
#include <iomanip>
#include <random>
#include <functional>
#include <memory>

// ============================================================
// CORE DATA STRUCTURES
// ============================================================
struct PopulationRecord {
    std::string country;
    std::string iso3;
    int year;
    double population;
    double birth_rate;
    double death_rate;
    double fertility_rate;
    double life_expectancy;
    double urban_population_pct;
    double gdp_per_capita;
    double density;
    double net_migration;
    double growth_rate;
};

struct PredictionResult {
    int year;
    double predicted;
    double lower_bound;
    double upper_bound;
    double confidence;
};

struct ClusterResult {
    int cluster_id;
    std::string country;
    double x, y;    // 2D projection
    double score;
};

// ============================================================
// ALGORITHMS ENGINE
// ============================================================
class PopulationEngine {
public:

    // --- LOGISTIC GROWTH MODEL ---
    // P(t) = K / (1 + ((K - P0)/P0) * exp(-r*t))
    static std::vector<PredictionResult> logisticGrowth(
        const std::vector<double>& years,
        const std::vector<double>& populations,
        const std::vector<int>& futureYears,
        double carryingCapacity = 1.2e10
    ) {
        if (years.size() < 3) throw std::invalid_argument("Need at least 3 data points");

        // Fit r via nonlinear least squares (gradient descent)
        double P0 = populations[0];
        double K = carryingCapacity;
        double r = estimateGrowthRate(years, populations, K);

        std::vector<PredictionResult> results;
        double baseYear = years[0];

        for (int fy : futureYears) {
            double t = fy - baseYear;
            double pred = K / (1.0 + ((K - P0) / P0) * std::exp(-r * t));
            
            // Uncertainty grows with time
            double residualStd = calculateResidualStd(years, populations, P0, K, r, baseYear);
            double timeScale = std::sqrt(static_cast<double>(fy - years.back()));
            double margin = residualStd * timeScale * 1.96; // 95% CI

            PredictionResult res;
            res.year = fy;
            res.predicted = pred;
            res.lower_bound = std::max(0.0, pred - margin);
            res.upper_bound = pred + margin;
            res.confidence = std::max(0.0, 1.0 - (timeScale / 50.0));
            results.push_back(res);
        }
        return results;
    }

    // --- LESLIE MATRIX (AGE-STRUCTURED MODEL) ---
    static std::vector<double> leslieMatrixProject(
        const std::vector<double>& ageDistribution,
        const std::vector<double>& fertilityRates,
        const std::vector<double>& survivalRates,
        int steps
    ) {
        size_t n = ageDistribution.size();
        if (fertilityRates.size() != n || survivalRates.size() != n - 1)
            throw std::invalid_argument("Leslie matrix dimension mismatch");

        // Build Leslie matrix (flat)
        std::vector<std::vector<double>> L(n, std::vector<double>(n, 0.0));
        for (size_t i = 0; i < n; ++i) L[0][i] = fertilityRates[i];
        for (size_t i = 1; i < n; ++i) L[i][i-1] = survivalRates[i-1];

        // Project forward
        std::vector<double> pop = ageDistribution;
        for (int s = 0; s < steps; ++s) {
            std::vector<double> next(n, 0.0);
            for (size_t i = 0; i < n; ++i)
                for (size_t j = 0; j < n; ++j)
                    next[i] += L[i][j] * pop[j];
            pop = next;
        }
        return pop;
    }

    // --- ARIMA-LIKE TIME SERIES (AR(2) + MA(1) + differencing) ---
    static std::vector<PredictionResult> arimaForecast(
        const std::vector<double>& series,
        const std::vector<int>& futurePeriods,
        int p = 2, int d = 1, int q = 1
    ) {
        if (series.size() < static_cast<size_t>(p + d + q + 2))
            throw std::invalid_argument("Insufficient data for ARIMA");

        // Difference series d times
        std::vector<double> diff = series;
        std::vector<std::vector<double>> diffs;
        for (int i = 0; i < d; ++i) {
            diffs.push_back(diff);
            std::vector<double> tmp;
            for (size_t j = 1; j < diff.size(); ++j)
                tmp.push_back(diff[j] - diff[j-1]);
            diff = tmp;
        }

        // Fit AR(p) via Yule-Walker
        std::vector<double> ar = yuleWalker(diff, p);
        
        // Compute residuals for MA
        std::vector<double> residuals;
        for (size_t i = p; i < diff.size(); ++i) {
            double pred = 0.0;
            for (int j = 0; j < p; ++j) pred += ar[j] * diff[i - 1 - j];
            residuals.push_back(diff[i] - pred);
        }
        double ma1 = (q > 0 && residuals.size() > 1) ?
            std::inner_product(residuals.begin(), residuals.end()-1, residuals.begin()+1, 0.0) /
            std::inner_product(residuals.begin(), residuals.end()-1, residuals.begin(), 0.0) : 0.0;

        // Forecast
        std::vector<double> extended = diff;
        std::vector<double> extResid = residuals;
        int lastPeriod = static_cast<int>(series.size()) - 1;
        
        double residStd = 0.0;
        if (!residuals.empty()) {
            double mean = std::accumulate(residuals.begin(), residuals.end(), 0.0) / residuals.size();
            for (auto& r : residuals) residStd += (r - mean) * (r - mean);
            residStd = std::sqrt(residStd / residuals.size());
        }

        std::vector<PredictionResult> results;
        int maxFuture = *std::max_element(futurePeriods.begin(), futurePeriods.end());
        std::vector<double> diffForecast;

        for (int step = 1; step <= maxFuture - lastPeriod; ++step) {
            double val = 0.0;
            for (int j = 0; j < p && j < static_cast<int>(extended.size()); ++j)
                val += ar[j] * extended[extended.size() - 1 - j];
            if (q > 0 && !extResid.empty())
                val += ma1 * extResid.back();
            extended.push_back(val);
            extResid.push_back(0.0);
            diffForecast.push_back(val);
        }

        // Invert differencing
        std::vector<double> forecast;
        std::vector<double> last_vals;
        for (int i = 0; i < d; ++i) last_vals.push_back(diffs[d - 1 - i].back());

        for (size_t i = 0; i < diffForecast.size(); ++i) {
            double v = diffForecast[i];
            for (int dd = 0; dd < d; ++dd) {
                if (i == 0) v += last_vals[dd];
                else v += (dd == 0 ? forecast[i-1] : 0.0);
            }
            forecast.push_back(d > 0 ? series.back() + (i + 1) * diffForecast[i] : v);
        }

        // Simpler inversion: cumsum approach
        forecast.clear();
        std::vector<double> cumDiff = diffForecast;
        if (d >= 1) {
            double last = series.back();
            for (auto& v : cumDiff) { last += v; forecast.push_back(last); }
        } else {
            forecast = cumDiff;
        }

        for (int fp : futurePeriods) {
            int idx = fp - lastPeriod - 1;
            if (idx < 0 || idx >= static_cast<int>(forecast.size())) continue;
            double pred = forecast[idx];
            double horizon = static_cast<double>(idx + 1);
            double margin = residStd * std::sqrt(horizon) * 1.96;

            PredictionResult res;
            res.year = fp;
            res.predicted = std::max(0.0, pred);
            res.lower_bound = std::max(0.0, pred - margin);
            res.upper_bound = pred + margin;
            res.confidence = std::max(0.1, std::exp(-0.05 * horizon));
            results.push_back(res);
        }
        return results;
    }

    // --- K-MEANS CLUSTERING ---
    static std::vector<ClusterResult> kMeansClustering(
        const std::vector<std::string>& countries,
        const std::vector<std::vector<double>>& features,
        int k = 5,
        int maxIter = 200
    ) {
        if (countries.empty() || features.empty()) return {};
        int n = features.size();
        int dim = features[0].size();

        // Normalize features
        std::vector<double> means(dim, 0.0), stds(dim, 0.0);
        for (auto& f : features)
            for (int d = 0; d < dim; ++d) means[d] += f[d];
        for (auto& m : means) m /= n;
        for (auto& f : features)
            for (int d = 0; d < dim; ++d) stds[d] += (f[d] - means[d]) * (f[d] - means[d]);
        for (auto& s : stds) s = std::sqrt(s / n) + 1e-10;

        std::vector<std::vector<double>> normalized(n, std::vector<double>(dim));
        for (int i = 0; i < n; ++i)
            for (int d = 0; d < dim; ++d)
                normalized[i][d] = (features[i][d] - means[d]) / stds[d];

        // Initialize centroids (k-means++)
        std::mt19937 rng(42);
        std::vector<std::vector<double>> centroids;
        std::uniform_int_distribution<int> uni(0, n - 1);
        centroids.push_back(normalized[uni(rng)]);

        for (int c = 1; c < k; ++c) {
            std::vector<double> dists(n, 1e18);
            for (int i = 0; i < n; ++i)
                for (auto& cen : centroids)
                    dists[i] = std::min(dists[i], euclidean2(normalized[i], cen));
            std::discrete_distribution<int> dd(dists.begin(), dists.end());
            centroids.push_back(normalized[dd(rng)]);
        }

        std::vector<int> labels(n, 0);
        for (int iter = 0; iter < maxIter; ++iter) {
            bool changed = false;
            for (int i = 0; i < n; ++i) {
                int best = 0; double best_d = 1e18;
                for (int c = 0; c < k; ++c) {
                    double d = euclidean2(normalized[i], centroids[c]);
                    if (d < best_d) { best_d = d; best = c; }
                }
                if (best != labels[i]) { labels[i] = best; changed = true; }
            }
            if (!changed) break;

            centroids.assign(k, std::vector<double>(dim, 0.0));
            std::vector<int> counts(k, 0);
            for (int i = 0; i < n; ++i) {
                for (int d = 0; d < dim; ++d) centroids[labels[i]][d] += normalized[i][d];
                counts[labels[i]]++;
            }
            for (int c = 0; c < k; ++c)
                if (counts[c] > 0)
                    for (int d = 0; d < dim; ++d) centroids[c][d] /= counts[c];
        }

        // PCA to 2D for visualization
        auto proj = pca2D(normalized);

        std::vector<ClusterResult> results;
        for (int i = 0; i < n; ++i) {
            ClusterResult cr;
            cr.cluster_id = labels[i];
            cr.country = countries[i];
            cr.x = proj[i][0];
            cr.y = proj[i][1];
            cr.score = -euclidean2(normalized[i], centroids[labels[i]]);
            results.push_back(cr);
        }
        return results;
    }

    // --- DEMOGRAPHIC TRANSITION MODEL ---
    static std::map<std::string, double> demographicTransitionIndex(
        double birth_rate, double death_rate,
        double life_expectancy, double fertility_rate,
        double urbanization, double gdp_per_capita
    ) {
        std::map<std::string, double> result;
        
        // Stage 1: High stationary (birth>40, death>40)
        // Stage 2: Early expanding (birth>40, death declining)
        // Stage 3: Late expanding (birth declining, death<20)
        // Stage 4: Low stationary (birth<20, death<15)
        // Stage 5: Declining (birth<death)
        
        double score = 0.0;
        // Weighted multi-factor DTI
        score += (40.0 - birth_rate) / 40.0 * 25.0;
        score += (40.0 - death_rate) / 40.0 * 20.0;
        score += (life_expectancy - 40.0) / 45.0 * 25.0;
        score += (5.0 - fertility_rate) / 4.0 * 15.0;
        score += urbanization / 100.0 * 10.0;
        score += std::log10(std::max(100.0, gdp_per_capita)) / 5.0 * 5.0;

        score = std::max(0.0, std::min(100.0, score));
        result["dti_score"] = score;
        
        double stage;
        if (score < 20) stage = 1;
        else if (score < 40) stage = 2;
        else if (score < 60) stage = 3;
        else if (score < 80) stage = 4;
        else stage = 5;
        result["stage"] = stage;

        result["natural_growth"] = (birth_rate - death_rate) / 10.0;
        result["dependency_ratio_est"] = std::max(0.2, (5.0 - fertility_rate * 0.5) / 3.0);
        result["aging_index"] = std::max(0.0, (life_expectancy - 60.0) / 30.0) * 100.0;
        result["urbanization_pressure"] = (100.0 - urbanization) * birth_rate / 1000.0;
        return result;
    }

    // --- POPULATION MOMENTUM (Keyfitz) ---
    static double populationMomentum(
        double currentGrowthRate,
        double nrr,  // Net Reproduction Rate
        double meanGenLength = 27.5
    ) {
        if (nrr <= 0) return 0.0;
        // M ≈ (r_current * T) / ln(NRR) where T is mean generation length
        double lnNRR = std::log(nrr);
        if (std::abs(lnNRR) < 1e-9) return 1.0;
        return (currentGrowthRate / 100.0 * meanGenLength) / lnNRR;
    }

    // --- COHORT-COMPONENT METHOD ---
    static std::map<std::string, double> cohortComponent(
        double population,
        double birth_rate,
        double death_rate,
        double net_migration,
        int years
    ) {
        double P = population;
        double br = birth_rate / 1000.0;
        double dr = death_rate / 1000.0;
        double nm = net_migration;

        std::vector<double> trajectory;
        for (int y = 0; y < years; ++y) {
            double births = P * br;
            double deaths = P * dr;
            P = P + births - deaths + nm;
            P = std::max(0.0, P);
            trajectory.push_back(P);
        }

        std::map<std::string, double> result;
        result["final_population"] = trajectory.back();
        result["total_births"] = population * br * years;
        result["total_deaths"] = population * dr * years;
        result["net_change"] = trajectory.back() - population;
        result["avg_growth_rate"] = (std::log(trajectory.back()) - std::log(population)) / years * 100.0;
        return result;
    }

    // --- GINI COEFFICIENT (Population Inequality) ---
    static double giniCoefficient(const std::vector<double>& values) {
        if (values.empty()) return 0.0;
        std::vector<double> sorted = values;
        std::sort(sorted.begin(), sorted.end());
        int n = sorted.size();
        double sum = std::accumulate(sorted.begin(), sorted.end(), 0.0);
        if (sum == 0.0) return 0.0;
        double gini = 0.0;
        for (int i = 0; i < n; ++i) gini += (2.0 * (i + 1) - n - 1) * sorted[i];
        return gini / (n * sum);
    }

    // --- POPULATION DENSITY HOTSPOT DETECTION ---
    static std::vector<std::pair<double, double>> densityHotspots(
        const std::vector<double>& lats,
        const std::vector<double>& lons,
        const std::vector<double>& weights,
        double bandwidth = 5.0,
        int gridSize = 50
    ) {
        if (lats.empty()) return {};
        std::vector<std::pair<double, double>> hotspots;

        double minLat = *std::min_element(lats.begin(), lats.end());
        double maxLat = *std::max_element(lats.begin(), lats.end());
        double minLon = *std::min_element(lons.begin(), lons.end());
        double maxLon = *std::max_element(lons.begin(), lons.end());

        double latStep = (maxLat - minLat) / gridSize;
        double lonStep = (maxLon - minLon) / gridSize;

        // KDE (Kernel Density Estimation)
        double maxKDE = 0.0;
        std::vector<std::vector<double>> grid(gridSize, std::vector<double>(gridSize, 0.0));
        
        for (int gi = 0; gi < gridSize; ++gi) {
            for (int gj = 0; gj < gridSize; ++gj) {
                double lat = minLat + gi * latStep;
                double lon = minLon + gj * lonStep;
                double kde = 0.0;
                for (size_t k = 0; k < lats.size(); ++k) {
                    double d2 = (lat - lats[k]) * (lat - lats[k]) + (lon - lons[k]) * (lon - lons[k]);
                    kde += weights[k] * std::exp(-d2 / (2.0 * bandwidth * bandwidth));
                }
                grid[gi][gj] = kde;
                maxKDE = std::max(maxKDE, kde);
            }
        }

        // Find local maxima
        for (int gi = 1; gi < gridSize - 1; ++gi) {
            for (int gj = 1; gj < gridSize - 1; ++gj) {
                if (grid[gi][gj] >= grid[gi-1][gj] && grid[gi][gj] >= grid[gi+1][gj] &&
                    grid[gi][gj] >= grid[gi][gj-1] && grid[gi][gj] >= grid[gi][gj+1] &&
                    grid[gi][gj] / maxKDE > 0.3) {
                    hotspots.push_back({minLat + gi * latStep, minLon + gj * lonStep});
                }
            }
        }
        return hotspots;
    }

    // --- HOLT-WINTERS EXPONENTIAL SMOOTHING ---
    static std::vector<PredictionResult> holtWinters(
        const std::vector<double>& series,
        const std::vector<int>& horizons,
        double alpha = 0.3, double beta = 0.1
    ) {
        if (series.size() < 4) throw std::invalid_argument("Need >= 4 data points");
        
        double level = series[0];
        double trend = (series.back() - series[0]) / (series.size() - 1);

        for (size_t t = 1; t < series.size(); ++t) {
            double prevLevel = level;
            level = alpha * series[t] + (1 - alpha) * (level + trend);
            trend = beta * (level - prevLevel) + (1 - beta) * trend;
        }

        // Compute residuals
        double residStd = 0.0;
        double l = series[0], tr = (series[1] - series[0]);
        std::vector<double> fitted;
        for (size_t t = 1; t < series.size(); ++t) {
            double pred = l + tr;
            fitted.push_back(pred);
            double prevL = l;
            l = alpha * series[t] + (1 - alpha) * (l + tr);
            tr = beta * (l - prevL) + (1 - beta) * tr;
        }
        for (size_t i = 0; i < fitted.size(); ++i)
            residStd += (series[i+1] - fitted[i]) * (series[i+1] - fitted[i]);
        residStd = std::sqrt(residStd / fitted.size());

        std::vector<PredictionResult> results;
        int baseYear = static_cast<int>(series.size());
        for (int h : horizons) {
            double steps = h - baseYear;
            double pred = level + steps * trend;
            double margin = residStd * std::sqrt(steps) * 1.96;

            PredictionResult res;
            res.year = h;
            res.predicted = std::max(0.0, pred);
            res.lower_bound = std::max(0.0, pred - margin);
            res.upper_bound = pred + margin;
            res.confidence = std::max(0.1, std::exp(-0.03 * steps));
            results.push_back(res);
        }
        return results;
    }

    // --- BIRTH/DEATH RATE PROJECTIONS ---
    static std::map<std::string, std::vector<double>> rateProjections(
        double currentBirthRate,
        double currentDeathRate,
        double currentFertility,
        double currentLifeExp,
        int yearsAhead,
        const std::string& scenario  // "optimistic", "baseline", "pessimistic"
    ) {
        double bf = 1.0, df = 1.0;
        if (scenario == "optimistic") { bf = 0.97; df = 0.99; }
        else if (scenario == "pessimistic") { bf = 0.995; df = 1.002; }
        else { bf = 0.985; df = 0.997; }

        std::map<std::string, std::vector<double>> results;
        double br = currentBirthRate, dr = currentDeathRate;
        double fr = currentFertility, le = currentLifeExp;

        for (int y = 0; y < yearsAhead; ++y) {
            br = std::max(8.0, br * bf);
            dr = std::max(4.0, dr * df);
            fr = std::max(1.0, fr * (bf + 0.01));
            le = std::min(95.0, le + (scenario == "optimistic" ? 0.3 : scenario == "pessimistic" ? 0.1 : 0.2));

            results["birth_rate"].push_back(br);
            results["death_rate"].push_back(dr);
            results["fertility_rate"].push_back(fr);
            results["life_expectancy"].push_back(le);
            results["natural_growth"].push_back(br - dr);
        }
        return results;
    }

private:
    static double estimateGrowthRate(
        const std::vector<double>& years,
        const std::vector<double>& pops,
        double K
    ) {
        double P0 = pops[0];
        double r = 0.02; // initial guess
        double lr = 1e-5;

        for (int iter = 0; iter < 5000; ++iter) {
            double grad = 0.0, loss = 0.0;
            for (size_t i = 0; i < years.size(); ++i) {
                double t = years[i] - years[0];
                double denom = 1.0 + ((K - P0) / P0) * std::exp(-r * t);
                double pred = K / denom;
                double err = pred - pops[i];
                loss += err * err;
                double dpred_dr = K * ((K - P0) / P0) * t * std::exp(-r * t) / (denom * denom);
                grad += 2.0 * err * dpred_dr;
            }
            r -= lr * grad;
            if (std::abs(grad) < 1e-12) break;
        }
        return std::max(0.001, r);
    }

    static double calculateResidualStd(
        const std::vector<double>& years,
        const std::vector<double>& pops,
        double P0, double K, double r, double baseYear
    ) {
        double mse = 0.0;
        for (size_t i = 0; i < years.size(); ++i) {
            double t = years[i] - baseYear;
            double pred = K / (1.0 + ((K - P0) / P0) * std::exp(-r * t));
            double err = pred - pops[i];
            mse += err * err;
        }
        return std::sqrt(mse / years.size());
    }

    static std::vector<double> yuleWalker(const std::vector<double>& x, int p) {
        int n = x.size();
        std::vector<double> r(p + 1, 0.0);
        for (int lag = 0; lag <= p; ++lag) {
            for (int i = lag; i < n; ++i) r[lag] += x[i] * x[i - lag];
            r[lag] /= n;
        }
        // Solve Yule-Walker via Levinson-Durbin
        std::vector<double> phi(p, 0.0);
        std::vector<double> phiNew(p, 0.0);
        double err = r[0];
        phi[0] = r[1] / r[0];
        err *= (1.0 - phi[0] * phi[0]);

        for (int k = 1; k < p; ++k) {
            double lambda = r[k + 1];
            for (int j = 0; j < k; ++j) lambda -= phi[j] * r[k - j];
            lambda /= err;
            phiNew = phi;
            phiNew[k] = lambda;
            for (int j = 0; j < k; ++j) phiNew[j] = phi[j] - lambda * phi[k - 1 - j];
            phi = phiNew;
            err *= (1.0 - lambda * lambda);
        }
        return phi;
    }

    static double euclidean2(const std::vector<double>& a, const std::vector<double>& b) {
        double s = 0.0;
        for (size_t i = 0; i < a.size() && i < b.size(); ++i)
            s += (a[i] - b[i]) * (a[i] - b[i]);
        return s;
    }

    static std::vector<std::vector<double>> pca2D(const std::vector<std::vector<double>>& X) {
        int n = X.size(), dim = X[0].size();
        // Covariance matrix (simplified power iteration for top 2 components)
        std::vector<double> mean(dim, 0.0);
        for (auto& x : X) for (int d = 0; d < dim; ++d) mean[d] += x[d];
        for (auto& m : mean) m /= n;

        std::vector<std::vector<double>> centered(n, std::vector<double>(dim));
        for (int i = 0; i < n; ++i) for (int d = 0; d < dim; ++d) centered[i][d] = X[i][d] - mean[d];

        // Power iteration for PC1
        std::mt19937 rng(1);
        std::normal_distribution<double> nd;
        auto powerIter = [&](std::vector<double> v) {
            for (int iter = 0; iter < 50; ++iter) {
                std::vector<double> Av(dim, 0.0);
                for (int i = 0; i < n; ++i) {
                    double dot = 0.0;
                    for (int d = 0; d < dim; ++d) dot += centered[i][d] * v[d];
                    for (int d = 0; d < dim; ++d) Av[d] += dot * centered[i][d];
                }
                double norm = 0.0;
                for (auto& a : Av) norm += a * a;
                norm = std::sqrt(norm) + 1e-10;
                for (auto& a : Av) a /= norm;
                v = Av;
            }
            return v;
        };

        std::vector<double> v1(dim), v2(dim);
        for (int d = 0; d < dim; ++d) v1[d] = nd(rng);
        v1 = powerIter(v1);

        // Deflate for PC2
        for (int d = 0; d < dim; ++d) v2[d] = nd(rng);
        double dot = 0.0; for (int d = 0; d < dim; ++d) dot += v2[d] * v1[d];
        for (int d = 0; d < dim; ++d) v2[d] -= dot * v1[d];
        v2 = powerIter(v2);

        std::vector<std::vector<double>> proj(n, std::vector<double>(2));
        for (int i = 0; i < n; ++i) {
            for (int d = 0; d < dim; ++d) {
                proj[i][0] += centered[i][d] * v1[d];
                proj[i][1] += centered[i][d] * v2[d];
            }
        }
        return proj;
    }
};

// ============================================================
// PYTHON C API BINDING LAYER
// ============================================================

// Helper: PyList of doubles -> std::vector<double>
static std::vector<double> pyListToDoubles(PyObject* lst) {
    std::vector<double> v;
    if (!PyList_Check(lst)) return v;
    for (Py_ssize_t i = 0; i < PyList_Size(lst); ++i)
        v.push_back(PyFloat_AsDouble(PyList_GetItem(lst, i)));
    return v;
}

// Helper: PyList of ints -> std::vector<int>
static std::vector<int> pyListToInts(PyObject* lst) {
    std::vector<int> v;
    if (!PyList_Check(lst)) return v;
    for (Py_ssize_t i = 0; i < PyList_Size(lst); ++i)
        v.push_back((int)PyLong_AsLong(PyList_GetItem(lst, i)));
    return v;
}

// Helper: std::vector<double> -> PyList
static PyObject* doublesToPyList(const std::vector<double>& v) {
    PyObject* lst = PyList_New(v.size());
    for (size_t i = 0; i < v.size(); ++i)
        PyList_SetItem(lst, i, PyFloat_FromDouble(v[i]));
    return lst;
}

// Helper: PredictionResult vector -> PyList of dicts
static PyObject* predResultsToPyList(const std::vector<PredictionResult>& results) {
    PyObject* lst = PyList_New(results.size());
    for (size_t i = 0; i < results.size(); ++i) {
        PyObject* d = PyDict_New();
        PyDict_SetItemString(d, "year", PyLong_FromLong(results[i].year));
        PyDict_SetItemString(d, "predicted", PyFloat_FromDouble(results[i].predicted));
        PyDict_SetItemString(d, "lower_bound", PyFloat_FromDouble(results[i].lower_bound));
        PyDict_SetItemString(d, "upper_bound", PyFloat_FromDouble(results[i].upper_bound));
        PyDict_SetItemString(d, "confidence", PyFloat_FromDouble(results[i].confidence));
        PyList_SetItem(lst, i, d);
    }
    return lst;
}

// ============================================================
// EXPORTED FUNCTIONS
// ============================================================

static PyObject* py_logistic_growth(PyObject*, PyObject* args) {
    PyObject *pyYears, *pyPops, *pyFuture;
    double K = 1.2e10;
    if (!PyArg_ParseTuple(args, "OOO|d", &pyYears, &pyPops, &pyFuture, &K))
        return nullptr;
    try {
        auto years = pyListToDoubles(pyYears);
        auto pops = pyListToDoubles(pyPops);
        auto future = pyListToInts(pyFuture);
        auto res = PopulationEngine::logisticGrowth(years, pops, future, K);
        return predResultsToPyList(res);
    } catch (std::exception& e) {
        PyErr_SetString(PyExc_RuntimeError, e.what());
        return nullptr;
    }
}

static PyObject* py_arima_forecast(PyObject*, PyObject* args) {
    PyObject *pySeries, *pyFuture;
    int p = 2, d = 1, q = 1;
    if (!PyArg_ParseTuple(args, "OO|iii", &pySeries, &pyFuture, &p, &d, &q))
        return nullptr;
    try {
        auto series = pyListToDoubles(pySeries);
        auto future = pyListToInts(pyFuture);
        auto res = PopulationEngine::arimaForecast(series, future, p, d, q);
        return predResultsToPyList(res);
    } catch (std::exception& e) {
        PyErr_SetString(PyExc_RuntimeError, e.what());
        return nullptr;
    }
}

static PyObject* py_holt_winters(PyObject*, PyObject* args) {
    PyObject *pySeries, *pyHorizons;
    double alpha = 0.3, beta = 0.1;
    if (!PyArg_ParseTuple(args, "OO|dd", &pySeries, &pyHorizons, &alpha, &beta))
        return nullptr;
    try {
        auto series = pyListToDoubles(pySeries);
        auto horizons = pyListToInts(pyHorizons);
        auto res = PopulationEngine::holtWinters(series, horizons, alpha, beta);
        return predResultsToPyList(res);
    } catch (std::exception& e) {
        PyErr_SetString(PyExc_RuntimeError, e.what());
        return nullptr;
    }
}

static PyObject* py_leslie_matrix(PyObject*, PyObject* args) {
    PyObject *pyAgeDist, *pyFertility, *pySurvival;
    int steps = 10;
    if (!PyArg_ParseTuple(args, "OOO|i", &pyAgeDist, &pyFertility, &pySurvival, &steps))
        return nullptr;
    try {
        auto age = pyListToDoubles(pyAgeDist);
        auto fert = pyListToDoubles(pyFertility);
        auto surv = pyListToDoubles(pySurvival);
        auto res = PopulationEngine::leslieMatrixProject(age, fert, surv, steps);
        return doublesToPyList(res);
    } catch (std::exception& e) {
        PyErr_SetString(PyExc_RuntimeError, e.what());
        return nullptr;
    }
}

static PyObject* py_kmeans_cluster(PyObject*, PyObject* args) {
    PyObject *pyCountries, *pyFeatures;
    int k = 5;
    if (!PyArg_ParseTuple(args, "OO|i", &pyCountries, &pyFeatures, &k))
        return nullptr;

    std::vector<std::string> countries;
    for (Py_ssize_t i = 0; i < PyList_Size(pyCountries); ++i) {
        PyObject* s = PyList_GetItem(pyCountries, i);
        countries.push_back(PyUnicode_AsUTF8(s));
    }

    std::vector<std::vector<double>> features;
    for (Py_ssize_t i = 0; i < PyList_Size(pyFeatures); ++i) {
        PyObject* row = PyList_GetItem(pyFeatures, i);
        features.push_back(pyListToDoubles(row));
    }

    try {
        auto res = PopulationEngine::kMeansClustering(countries, features, k);
        PyObject* lst = PyList_New(res.size());
        for (size_t i = 0; i < res.size(); ++i) {
            PyObject* d = PyDict_New();
            PyDict_SetItemString(d, "cluster_id", PyLong_FromLong(res[i].cluster_id));
            PyDict_SetItemString(d, "country", PyUnicode_FromString(res[i].country.c_str()));
            PyDict_SetItemString(d, "x", PyFloat_FromDouble(res[i].x));
            PyDict_SetItemString(d, "y", PyFloat_FromDouble(res[i].y));
            PyDict_SetItemString(d, "score", PyFloat_FromDouble(res[i].score));
            PyList_SetItem(lst, i, d);
        }
        return lst;
    } catch (std::exception& e) {
        PyErr_SetString(PyExc_RuntimeError, e.what());
        return nullptr;
    }
}

static PyObject* py_demographic_transition(PyObject*, PyObject* args) {
    double br, dr, le, fr, urb, gdp;
    if (!PyArg_ParseTuple(args, "dddddd", &br, &dr, &le, &fr, &urb, &gdp))
        return nullptr;
    auto res = PopulationEngine::demographicTransitionIndex(br, dr, le, fr, urb, gdp);
    PyObject* d = PyDict_New();
    for (auto& kv : res)
        PyDict_SetItemString(d, kv.first.c_str(), PyFloat_FromDouble(kv.second));
    return d;
}

static PyObject* py_cohort_component(PyObject*, PyObject* args) {
    double population, br, dr, nm;
    int years;
    if (!PyArg_ParseTuple(args, "ddddi", &population, &br, &dr, &nm, &years))
        return nullptr;
    auto res = PopulationEngine::cohortComponent(population, br, dr, nm, years);
    PyObject* d = PyDict_New();
    for (auto& kv : res)
        PyDict_SetItemString(d, kv.first.c_str(), PyFloat_FromDouble(kv.second));
    return d;
}

static PyObject* py_gini(PyObject*, PyObject* args) {
    PyObject* pyVals;
    if (!PyArg_ParseTuple(args, "O", &pyVals)) return nullptr;
    auto vals = pyListToDoubles(pyVals);
    return PyFloat_FromDouble(PopulationEngine::giniCoefficient(vals));
}

static PyObject* py_population_momentum(PyObject*, PyObject* args) {
    double growthRate, nrr, T = 27.5;
    if (!PyArg_ParseTuple(args, "dd|d", &growthRate, &nrr, &T)) return nullptr;
    return PyFloat_FromDouble(PopulationEngine::populationMomentum(growthRate, nrr, T));
}

static PyObject* py_rate_projections(PyObject*, PyObject* args) {
    double br, dr, fr, le;
    int years;
    const char* scenario;
    if (!PyArg_ParseTuple(args, "ddddis", &br, &dr, &fr, &le, &years, &scenario))
        return nullptr;
    auto res = PopulationEngine::rateProjections(br, dr, fr, le, years, scenario);
    PyObject* d = PyDict_New();
    for (auto& kv : res)
        PyDict_SetItemString(d, kv.first.c_str(), doublesToPyList(kv.second));
    return d;
}

static PyObject* py_density_hotspots(PyObject*, PyObject* args) {
    PyObject *pyLats, *pyLons, *pyWeights;
    double bandwidth = 5.0;
    int gridSize = 50;
    if (!PyArg_ParseTuple(args, "OOO|di", &pyLats, &pyLons, &pyWeights, &bandwidth, &gridSize))
        return nullptr;
    auto lats = pyListToDoubles(pyLats);
    auto lons = pyListToDoubles(pyLons);
    auto weights = pyListToDoubles(pyWeights);
    auto res = PopulationEngine::densityHotspots(lats, lons, weights, bandwidth, gridSize);
    PyObject* lst = PyList_New(res.size());
    for (size_t i = 0; i < res.size(); ++i) {
        PyObject* pair = PyTuple_New(2);
        PyTuple_SetItem(pair, 0, PyFloat_FromDouble(res[i].first));
        PyTuple_SetItem(pair, 1, PyFloat_FromDouble(res[i].second));
        PyList_SetItem(lst, i, pair);
    }
    return lst;
}

// Method table
static PyMethodDef CoreMethods[] = {
    {"logistic_growth",      py_logistic_growth,      METH_VARARGS, "Logistic growth model prediction"},
    {"arima_forecast",       py_arima_forecast,        METH_VARARGS, "ARIMA time series forecast"},
    {"holt_winters",         py_holt_winters,          METH_VARARGS, "Holt-Winters exponential smoothing"},
    {"leslie_matrix",        py_leslie_matrix,         METH_VARARGS, "Leslie matrix age-structured projection"},
    {"kmeans_cluster",       py_kmeans_cluster,        METH_VARARGS, "K-Means clustering with PCA"},
    {"demographic_transition", py_demographic_transition, METH_VARARGS, "Demographic Transition Index"},
    {"cohort_component",     py_cohort_component,      METH_VARARGS, "Cohort-component projection"},
    {"gini_coefficient",     py_gini,                  METH_VARARGS, "Gini coefficient"},
    {"population_momentum",  py_population_momentum,   METH_VARARGS, "Keyfitz population momentum"},
    {"rate_projections",     py_rate_projections,      METH_VARARGS, "Birth/death rate scenario projections"},
    {"density_hotspots",     py_density_hotspots,      METH_VARARGS, "KDE-based density hotspot detection"},
    {nullptr, nullptr, 0, nullptr}
};

static struct PyModuleDef coremodule = {
    PyModuleDef_HEAD_INIT, "pop_core", "World Population Analyzer C++ Core", -1, CoreMethods
};

PyMODINIT_FUNC PyInit_pop_core(void) {
    return PyModule_Create(&coremodule);
}
