import time
import sys
sys.path.insert(0, r'E:\Orchestrate\hackerrank-orchestrate-december26')

start = time.time()

# Run main function
from code.main import main
main()

end = time.elapsed = time.time() - start
print(f"\nWall-clock time: {elapsed:.1f}s")
