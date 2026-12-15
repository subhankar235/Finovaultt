import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import ExecutionGraph from '../components/command/ExecutionGraph';

describe('ExecutionGraph', () => {
  it('shows the first real task while later pending tasks wait to be revealed', () => {
    render(<ExecutionGraph
      commandStatus="running"
      tasks={[
        { task_id: 'task-1', step: 1, description: 'Load FDR records', status: 'running' },
        { task_id: 'task-2', step: 2, description: 'Summarize records', status: 'pending', dependencies: ['task-1'] },
      ]}
    />);

    expect(screen.getByRole('button', { name: /Load FDR records/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Summarize records/i })).not.toBeInTheDocument();
    expect(screen.getByText(/1 upcoming step will appear/i)).toBeInTheDocument();
  });

  it('shows the next task when its predecessor has actually completed', () => {
    render(<ExecutionGraph
      commandStatus="running"
      tasks={[
        { task_id: 'task-1', step: 1, description: 'Load FDR records', status: 'succeeded' },
        { task_id: 'task-2', step: 2, description: 'Summarize records', status: 'pending', dependencies: ['task-1'] },
      ]}
    />);

    expect(screen.getByRole('button', { name: /Load FDR records/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Summarize records/i })).toBeInTheDocument();
  });

  it('reveals each subtask block as its phase actually starts', () => {
    const baseTask = {
      task_id: 'task-1',
      step: 1,
      description: 'List recent FDRs',
      status: 'running',
    };
    const phases = (third) => [
      { step: 1, label: 'Check authorization and prerequisites', status: 'succeeded' },
      { step: 2, label: 'Run list recent fdrs', status: third ? 'succeeded' : 'running' },
      { step: 3, label: 'Validate and persist result', status: third },
    ];
    const { rerender } = render(<ExecutionGraph
      commandStatus="running"
      tasks={[{ ...baseTask, execution_steps: phases(null) }]}
    />);

    expect(screen.getByRole('button', { name: /Check authorization and prerequisites/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Run list recent fdrs/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Validate and persist result/i })).not.toBeInTheDocument();
    expect(screen.getByText(/1 upcoming step will appear/i)).toBeInTheDocument();

    rerender(<ExecutionGraph
      commandStatus="running"
      tasks={[{ ...baseTask, execution_steps: phases('succeeded') }]}
    />);

    expect(screen.getByRole('button', { name: /Validate and persist result/i })).toBeInTheDocument();
    expect(screen.queryByText(/upcoming step will appear/i)).not.toBeInTheDocument();
  });
});
