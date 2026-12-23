def evidence_graph(event):
    event_node = "event:" + event["event_id"]
    place_node = "site:" + event["site_id"]
    nodes = [{"id": event_node, "type": "event", "label": event["event_type"], "status": event["status"]},
             {"id": place_node, "type": "place", "label": event["site_name"]}]
    edges = [{"source": event_node, "target": place_node, "relation": "located_in"}]
    outcomes = {item["scene_id"]: item["outcome"] for item in event["evidence"]}
    for scene in event["scenes"]:
        scene_node = "observation:" + scene["scene_id"]
        nodes.append({"id": scene_node, "type": "observation", "timestamp": scene["acquired_at"],
                      "source": scene["source"], "synthetic": scene["synthetic"]})
        edges.append({"source": scene_node, "target": place_node, "relation": "observes"})
        if scene["scene_id"] in event["baseline_scene_ids"]:
            relation = "baseline_from"
        else:
            relation = {"supports": "supported_by", "contradicts": "contradicted_by", "unknown": "unknown_evidence"}.get(outcomes.get(scene["scene_id"]))
        if relation:
            edges.append({"source": event_node, "target": scene_node, "relation": relation})
    return {"nodes": nodes, "edges": edges, "revision": event["revision"],
            "scope": "Deterministic event provenance graph; no inferred real-world ontology"}