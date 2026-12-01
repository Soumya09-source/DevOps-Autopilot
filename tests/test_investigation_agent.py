from agents.investigation_agent import investigate

def test_multiple_failure_signals_are_ambiguous():
    result = investigate("ERROR: Build failed due to missing dependency.\nERROR: Test case failed.\nERROR: Docker image build failed.")
    assert result["category"] == "ambiguous"
    assert result["confidence"] < .5
    assert result["missing_information"]

def test_specific_dependency_error_is_classified():
    result = investigate("ERROR: No matching distribution found for example-package")
    assert result["category"] == "dependency"
