"""Check completed reports during a sequence of small-signal rotor-angle studies.

The two adapters implement the closed-form and forward-Euler trajectories of
one linear oscillator. Neither adapter represents a commercial simulator.
"""
import argparse
import asyncio
import math

from cross_engine_validation import EngineEndpoint, StudySpec, run_cross_engine_transient_study


async def analytic(study):
    a = study["disturbance"]["angle_rad"]
    # delta'' + 0.4 delta' + 4 delta = 0, initial speed zero.
    wd = math.sqrt(4 - 0.2**2)
    angles = [a * math.exp(-0.2*t) * (math.cos(wd*t) + 0.2/wd*math.sin(wd*t))
              for t in (i * 0.02 for i in range(101))]
    return {"angle_rad": angles}


async def euler(study):
    delta, speed = study["disturbance"]["angle_rad"], 0.0
    angles = [delta]
    for _ in range(100):
        delta, speed = delta + 0.02*speed, speed - 0.02*(4*delta + 0.4*speed)
        angles.append(delta)
    return {"angle_rad": angles}


async def measure(expected):
    scratch = {"angle": {}}
    def compare(a, b):
        error = max(abs(x-y) for x,y in zip(a["angle_rad"],b["angle_rad"],strict=True))
        scratch["angle"]["max_error_rad"] = error
        return scratch
    reports = []
    independent = []
    for amp in (0.05,0.2):
        study = StudySpec(study_id=f"oscillator-{amp}",case_id="linear-swing",
                          disturbance={"angle_rad":amp},parameters={"dt":0.02},start_time_s=0,end_time_s=2)
        report = await run_cross_engine_transient_study(study,EngineEndpoint("analytic",analytic),
                                                       EngineEndpoint("Euler",euler),compare)
        assert report.to_dict()["status"] == "compared"
        independent.append(report.to_dict()["comparison"]["angle"]["max_error_rad"])
        reports.append(report)
    saved = [r.to_dict()["comparison"]["angle"]["max_error_rad"] for r in reports]
    assert math.isclose(independent[1],4*independent[0]) and independent[0] > 0
    assert saved == (independent if expected=="preserved" else [independent[1]]*2), (saved, independent)
    print({"observed_at_completion":independent,"later_serialization":saved,"expected_behavior":expected})


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--expect", choices=["preserved","overwritten"], default="preserved")
    asyncio.run(measure(p.parse_args().expect))
