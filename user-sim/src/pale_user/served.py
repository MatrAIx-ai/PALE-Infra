"""Who answered, as a model's provider reported it, for the record of a run."""

from __future__ import annotations

from typing import Any, Dict, Optional


class Served:
    """Who answered, as the provider reported it.

    - models: the models that wrote the answers, by the name the provider
      gave back with each answer (it can differ from the name asked for, when
      that name is an alias or a fallback model answered);
    - also_used: models the provider reports having used that wrote no
      answer. The Claude Code program, for one, sometimes has a small model
      read the input and write a few tokens of its own; what for, it does
      not say;
    - program: the version of the program that ran the model, where there is one;
    - effort: the effort asked for; None for the provider's default.

    Nothing here is guessed: a provider that reports nothing leaves it empty.
    """

    def __init__(self, effort: Optional[str] = None) -> None:
        self.models: set = set()
        self.reported: set = set()
        self.program: Optional[str] = None
        self.effort = effort

    def saw(self, model: Any = None, program: Any = None) -> None:
        """`model` wrote an answer; `program` is the version of the program."""
        if isinstance(model, str) and model.strip():
            self.models.add(model.strip())
        if isinstance(program, str) and program.strip():
            self.program = program.strip()

    def used(self, models: Any) -> None:
        """The provider reports having used these models, answering or not."""
        for model in models or ():
            if isinstance(model, str) and model.strip():
                self.reported.add(model.strip())

    def to_dict(self) -> Dict[str, Any]:
        return {"models": sorted(self.models), "also_used": sorted(self.reported - self.models),
                "program": self.program, "effort": self.effort}
