use super::*;
use vfy_core::test_execution::{ExecutionOutcome, ExecutionPhase, PhasePayload};
use vfy_core::test_plan::TestId;

#[test]
fn worker_graphs_follow_replaced_phases_and_first_duplicate_case() {
    let test = TestId::from_index(3);
    let mut cases = [
        CaseResult::new("case".into(), 0.0, Vec::new()),
        CaseResult::new("case".into(), 0.0, Vec::new()),
    ];
    for case in &mut cases {
        case.set_test_id(test);
    }
    let mut buffers = ReportBuffers::default();
    for (phase, graph) in [
        (ExecutionPhase::Setup, Some(serde_json::json!("initial"))),
        (ExecutionPhase::Call, Some(serde_json::json!("call"))),
        (ExecutionPhase::Setup, None),
    ] {
        buffers.push(
            test,
            "case".into(),
            ReportSnapshot::Phase(PhaseResult::new(
                ExecutionOutcome::Failed,
                phase,
                0.0,
                PhasePayload::default(),
            )),
        );
        if let Some(graph) = graph {
            buffers.graphs.insert(buffers.deliveries.len() - 1, graph);
        }
    }
    buffers.bind_cases(&cases);
    let graphs = buffers.apply(&mut cases, true).unwrap();
    assert_eq!(
        cases[0]
            .phases
            .iter()
            .map(|phase| phase.phase)
            .collect::<Vec<_>>(),
        [ExecutionPhase::Setup, ExecutionPhase::Call]
    );
    assert_eq!(
        graphs,
        [vec![None, Some(serde_json::json!("call"))], vec![]]
    );
    assert!(cases[1].phases.is_empty());
}
