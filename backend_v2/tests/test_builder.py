"""`WorkflowBuilder.build` produces a dispatchable graph.

This file used to be a scratch script: it appended a hardcoded absolute path
(`/home/thenaha/containers/...`) to `sys.path`, pretty-printed the graph and
asserted nothing, so it could never fail — a regression that dropped the
checkpoint or the LoRA from the graph would have passed the suite.
"""

from core.workflow_builder import GeneratorOptions, WorkflowBuilder


def _nodes_by_type(workflow: dict) -> dict[str, dict]:
    return {node["class_type"]: node for node in workflow.values()}


def test_build_emits_a_connected_graph_with_the_checkpoint_and_lora():
    options = GeneratorOptions(
        prompt="A cute cat",
        checkpoint="model.safetensors",
        loras=[{"name": "cat.safetensors", "strength": 0.8}],
    )

    workflow = WorkflowBuilder().build(options)

    assert workflow, "a built workflow must not be empty"
    nodes = _nodes_by_type(workflow)

    checkpoint = nodes["CheckpointLoaderSimple"]
    assert checkpoint["inputs"]["ckpt_name"] == "model.safetensors"

    lora = nodes["LoraLoader"]
    assert lora["inputs"]["lora_name"] == "cat.safetensors"
    if "strength_model" in lora["inputs"]:
        assert lora["inputs"]["strength_model"] == 0.8
    # The LoRA is chained to the checkpoint, not floated beside it.
    assert lora["inputs"]["model"] == [checkpoint_node_id(workflow, "CheckpointLoaderSimple"), 0]

    positive = next(
        node for node in workflow.values()
        if node["class_type"] == "CLIPTextEncode" and node["inputs"].get("text") == "A cute cat"
    )
    assert positive["inputs"]["clip"] == [
        checkpoint_node_id(workflow, "LoraLoader"), 1
    ], "the prompt must encode through the LoRA-patched text encoder"

    assert "KSampler" in nodes
    sampler = nodes["KSampler"]
    assert sampler["inputs"]["model"] == [checkpoint_node_id(workflow, "LoraLoader"), 0]


def test_build_accepts_a_plain_dict():
    """`build` coerces a dict payload, which is how the routes call it."""
    workflow = WorkflowBuilder().build({"prompt": "cat", "checkpoint": "model.safetensors"})
    assert "CheckpointLoaderSimple" in _nodes_by_type(workflow)


def checkpoint_node_id(workflow: dict, class_type: str):
    """The graph key (an integer-like string) of the single node of a type."""
    matches = [node_id for node_id, node in workflow.items() if node["class_type"] == class_type]
    assert len(matches) == 1, f"expected exactly one {class_type}, found {matches}"
    return matches[0]
