from .policy import POLICY
from .spectral import indices


def baseline_for(scenes):
    usable = [scene for scene in scenes if scene["summary"]["usable_fraction"] >= POLICY["minimum_usable_fraction"]]
    if len(usable) < 2:
        return None, []
    baseline = usable[:2]
    products = [indices(scene["arrays"]) for scene in baseline]
    valid = products[0]["valid"] & products[1]["valid"]
    return {"valid": valid, **{key: (products[0][key] + products[1][key]) / 2
                                for key in ("ndvi", "ndbi", "ndwi")}}, baseline


def change_masks(arrays, baseline):
    current = indices(arrays)
    valid = current["valid"] & baseline["valid"]
    decline = baseline["ndvi"] - current["ndvi"]
    increase = current["ndbi"] - baseline["ndbi"]
    return {
        "vegetation_loss": valid & (decline >= POLICY["ndvi_decline"]),
        "built_up_signal": valid & (increase >= POLICY["ndbi_increase"]) & (decline >= 0.1),
    }, valid