import uuid
from services.utils import norm_id

def test_norm_id():
    u = uuid.uuid4()
    s = str(u)
    assert norm_id(u) == norm_id(s) == s
    print("Test passed: UUID and string ID compare equal with norm_id.")

if __name__ == "__main__":
    test_norm_id()
