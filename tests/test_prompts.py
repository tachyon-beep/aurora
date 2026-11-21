import agent


def test_stock_opening_explains_done_without_requiring_a_choice_log():
    system, user = agent.build_initial_conversation()
    assert "Calling the done tool ends this life. Another begins here." in system["content"]
    assert "Record what you chose not to do" not in system["content"]
    assert user == {"role": "user", "content": "Continue until you call the done tool."}
