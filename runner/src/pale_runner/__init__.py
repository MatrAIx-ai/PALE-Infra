"""Runner for Personal Agents' Last Exam.

It loads a task into the Apps of the public runtime, keeps their clocks on the
task's timeline, connects the agent under test to the Apps and to the simulated
user, and writes down what happened.
"""

# The version of this infrastructure: the runner and the simulated user have one, said in CHANGELOG.md
# and as the tag of the release (v0.3.1). A run's record and a package's manifest name it.
__version__ = "0.3.1"
