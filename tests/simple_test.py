import pytest
from unittest.mock import MagicMock
from decimal import Decimal

# Simple test to check if the environment works
@pytest.mark.asyncio
async def test_basic():
    """Basic test to verify environment setup."""
    # Test MagicMock import
    mock = MagicMock()
    assert mock is not None
    
    # Test basic operations
    result = "test passed"
    assert result == "test passed"
    
    print("✓ Simple test passed")

if __name__ == "__main__":
    pytest.main([__file__, "-v"])