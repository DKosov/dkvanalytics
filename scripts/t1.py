from __future__ import annotations

import hashlib
from typing import Dict, List, Optional

# Number of allowed faulty nodes (f = 1 means we need at least 3f + 1 = 4 nodes)
F_FAULTY = 1
TOTAL_NODES = 3 * F_FAULTY + 1


class Message:
    def __init__(self, msg_type: str, view: int, seq: int, value: str, sender: int) -> None:
        self.type = msg_type     # "PRE-PREPARE", "PREPARE", or "COMMIT"
        self.view = view         # Current view (epoch)
        self.seq = seq           # Sequence number for ordering
        self.value = value       # The payload/block
        self.sender = sender     # ID of the sending node

    def digest(self) -> str:
        data = f"{self.view}-{self.seq}-{self.value}"
        return hashlib.sha256(data.encode()).hexdigest()


class BFTNode:
    def __init__(self, node_id: int, is_byzantine: bool = False) -> None:
        self.node_id = node_id
        self.is_byzantine = is_byzantine
        self.view = 0
        self.seq_counter = 0
        
        # Message logs
        self.prepare_logs: Dict[str, List[Message]] = {}  # digest -> list of Prepare msgs
        self.commit_logs: Dict[str, List[Message]] = {}   # digest -> list of Commit msgs
        
        # Node state
        self.committed_value: Optional[str] = None

    def network_broadcast(self, msg: Message, cluster: List[BFTNode]) -> None:
        """Simulates network broadcasting."""
        for node in cluster:
            if self.is_byzantine:
                # Byzantine behavior: Send mutated/corrupted data to half the network
                if node.node_id % 2 == 0:
                    corrupted_msg = Message(msg.type, msg.view, msg.seq, "MALICIOUS_DATA", self.node_id)
                    node.receive_message(corrupted_msg, cluster)
                    continue
            node.receive_message(msg, cluster)

    def propose(self, value: str, cluster: List[BFTNode]) -> None:
        """Phase 0: Primary node proposes a value (Pre-Prepare)."""
        if self.node_id != (self.view % TOTAL_NODES):
            print(f"Node {self.node_id} is not the primary for view {self.view}!")
            return

        self.seq_counter += 1
        print(f"\n[LEADER] Node {self.node_id} proposes '{value}' (Seq: {self.seq_counter})")
        
        pp_msg = Message("PRE-PREPARE", self.view, self.seq_counter, value, self.node_id)
        self.network_broadcast(pp_msg, cluster)

    def receive_message(self, msg: Message, cluster: List[BFTNode]) -> None:
        """Main BFT State Machine handling incoming messages."""
        if self.committed_value is not None:
            return  # Already finalized

        digest = msg.digest()

        # Phase 1: Handling Pre-Prepare -> Sending Prepare
        if msg.type == "PRE-PREPARE":
            # (In production, validate signature and sequence numbers here)
            print(f"  Node {self.node_id} received PRE-PREPARE from Node {msg.sender}")
            
            prep_msg = Message("PREPARE", msg.view, msg.seq, msg.value, self.node_id)
            self.network_broadcast(prep_msg, cluster)

        # Phase 2: Handling Prepare -> Gathering 2f + 1 prepares -> Sending Commit
        elif msg.type == "PREPARE":
            if digest not in self.prepare_logs:
                self.prepare_logs[digest] = []
            
            # Prevent duplicate logs from the same node
            if not any(m.sender == msg.sender for m in self.prepare_logs[digest]):
                self.prepare_logs[digest].append(msg)

            # Quorum check: Need 2f prepares from peers (plus 1 pre-prepare implicitly = 2f+1)
            if len(self.prepare_logs[digest]) == (2 * F_FAULTY) and digest not in self.commit_logs:
                print(f"    -> Node {self.node_id} reached Prepared state for digest {digest[:8]}. Broadcasting COMMIT.")
                commit_msg = Message("COMMIT", msg.view, msg.seq, msg.value, self.node_id)
                self.network_broadcast(commit_msg, cluster)

        # Phase 3: Handling Commit -> Gathering 2f + 1 commits -> Committing to ledger
        elif msg.type == "COMMIT":
            print("COMMIT")
            if digest not in self.commit_logs:
                self.commit_logs[digest] = []

            if not any(m.sender == msg.sender for m in self.commit_logs[digest]):
                self.commit_logs[digest].append(msg)

            # Quorum check: Need 2f + 1 commits to finalize
            if len(self.commit_logs[digest]) == (2 * F_FAULTY + 1) and self.committed_value is None:
                self.committed_value = msg.value
                print(f"🎉 🎉 [SUCCESS] Node {self.node_id} COMMITTED value: '{self.committed_value}'")


# --- Execution Simulation ---
if __name__ == "__main__":
    # Initialize 4 nodes (0, 1, 2 are honest, 3 is Byzantine/Malicious)
    network_nodes = [
        BFTNode(node_id=0, is_byzantine=False),
        BFTNode(node_id=1, is_byzantine=False),
        BFTNode(node_id=2, is_byzantine=False),
        BFTNode(node_id=3, is_byzantine=True)
    ]

    # Node 0 is the leader (view 0 % 4 = 0) and proposes a block
    leader = network_nodes[0]
    leader.propose(value="Tx_Block_A", cluster=network_nodes)
