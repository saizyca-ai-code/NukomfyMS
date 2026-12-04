"""錯誤分類（docs/DESIGN.md §9.4）。"""

from nms_worker.task import classify_rejection, is_oom


def test_missing_node_formats():
    assert classify_rejection({"error": {"type": "missing_node_type", "message": "Node 'Foo' not found"}})[0] == "missing_node"
    assert classify_rejection({"error": {"type": "invalid_prompt",
                                         "message": "Cannot execute because node Foo does not exist."}})[0] == "missing_node"


def test_missing_model():
    body = {"error": {"type": "prompt_outputs_failed_validation", "message": "x"},
            "node_errors": {"4": {"errors": [{"type": "value_not_in_list",
                                              "extra_info": {"input_name": "ckpt_name", "received_value": "sdxl.safetensors"}}]}}}
    code, msg = classify_rejection(body)
    assert code == "missing_model" and "sdxl.safetensors" in msg


def test_other_validation_is_invalid_input():
    body = {"error": {"type": "prompt_outputs_failed_validation", "message": "x"},
            "node_errors": {"4": {"errors": [{"type": "value_not_in_list",
                                              "extra_info": {"input_name": "sampler_name", "received_value": "euler_x"}}]}}}
    assert classify_rejection(body)[0] == "invalid_input"
    assert classify_rejection("oops")[0] == "invalid_input"


def test_validation_message_lists_node_errors():
    body = {"error": {"type": "prompt_outputs_failed_validation", "message": "Prompt outputs failed validation"},
            "node_errors": {
                "20": {"class_type": "ImageScaleToMaxDimension", "errors": [
                    {"type": "value_not_in_list", "details": "upscale_method: 1920 not in ['area', 'lanczos']",
                     "extra_info": {"received_value": 1920}}]},
                "74": {"class_type": "ImageScale", "errors": [
                    {"type": "value_not_in_list", "details": "crop: 'lanczos' not in ['disabled', 'center']"},
                    {"type": "value_not_in_list", "details": "upscale_method: 512 not in ['lanczos']"},
                    {"type": "x", "details": "y" * 500}]}}}
    code, msg = classify_rejection(body)
    assert code == "invalid_input"
    assert "節點 20 ImageScaleToMaxDimension：upscale_method: 1920 not in" in msg
    assert "節點 74 ImageScale：crop: 'lanczos'" in msg
    assert msg.endswith("另外 1 項")


def test_is_oom():
    assert is_oom({"exception_type": "torch.OutOfMemoryError", "exception_message": ""})
    assert is_oom({"exception_type": "RuntimeError", "exception_message": "CUDA out of memory. Tried to allocate"})
    assert is_oom({"exception_type": "RuntimeError", "exception_message": "Allocation on device 0 would exceed"})
    assert not is_oom({"exception_type": "ValueError", "exception_message": "bad shape"})
