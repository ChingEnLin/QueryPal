import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import PostgresDataExplorerPage from '../pages/PostgresDataExplorerPage';
import { getPgRows } from '../services/dbService';

const navigate = vi.hoisted(() => vi.fn());
vi.mock('react-router-dom', () => ({
  useNavigate: () => navigate,
  useParams: () => ({ serverId: 'server', database: 'db' }),
}));

vi.mock('../components/AppLayout', () => ({
  default: ({ children, onPgTableSelect }: {
    children: React.ReactNode;
    onPgTableSelect: (schema: string, table: string) => void;
  }) => (
    <div>
      <button onClick={() => onPgTableSelect('public', 'items')}>Items</button>
      <button onClick={() => onPgTableSelect('public', 'empty')}>Empty</button>
      {children}
    </div>
  ),
}));

vi.mock('../components/PgRowDrawer', () => ({
  default: ({ onDelete }: { onDelete: () => void }) => <button onClick={onDelete}>Delete row</button>,
}));

vi.mock('../services/dbService', () => ({
  getAuthenticatedToken: vi.fn().mockResolvedValue('token'),
  listPostgresServers: vi.fn().mockResolvedValue([{ id: 'server', name: 'Server' }]),
  getPgDatabases: vi.fn().mockResolvedValue(['db']),
  getPgSchema: vi.fn().mockResolvedValue([]),
  getPgTableInfo: vi.fn().mockResolvedValue({ columns: [{ name: 'id', type: 'integer', nullable: false, pk: true }] }),
  getPgRows: vi.fn(),
  pgInsertRow: vi.fn(),
  pgUpdateRow: vi.fn(),
  pgDeleteRow: vi.fn(),
}));

const rowsMock = vi.mocked(getPgRows);
let itemsTotal = 121;

beforeEach(() => {
  itemsTotal = 121;
  rowsMock.mockReset();
  rowsMock.mockImplementation(async (_token, args) => {
    const total = args.table === 'empty' ? 0 : args.filters?.length ? 1 : itemsTotal;
    return { columns: ['id'], rows: total ? [[(args.offset ?? 0) + 1]] : [], total, pk: ['id'] };
  });
});

async function openItems() {
  render(<PostgresDataExplorerPage />);
  fireEvent.click(await screen.findByText('Items'));
  await waitFor(() => expect(screen.getByLabelText('Current page')).toBeEnabled());
}

describe('PostgreSQL table pagination', () => {
  it('jumps to a page and keeps previous and next navigation in sync', async () => {
    await openItems();
    const input = screen.getByLabelText('Current page');
    fireEvent.change(input, { target: { value: '3' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(rowsMock).toHaveBeenLastCalledWith('token', expect.objectContaining({ limit: 50, offset: 100 })));
    await screen.findByText('101-121 of 121');
    expect(screen.getByTitle('Next page')).toBeDisabled();
    fireEvent.click(screen.getByTitle('Previous page'));
    await screen.findByText('51-100 of 121');
    expect(input).toHaveValue('2');
    fireEvent.change(input, { target: { value: '1' } });
    fireEvent.blur(input);
    await screen.findByText('1-50 of 121');
    expect(screen.getByTitle('Previous page')).toBeDisabled();
  });

  it('rejects invalid page numbers without fetching', async () => {
    await openItems();
    const input = screen.getByLabelText('Current page');
    const calls = rowsMock.mock.calls.length;
    for (const value of ['', '0', '4', '2.5', '2abc', '-1']) {
      fireEvent.change(input, { target: { value } });
      fireEvent.keyDown(input, { key: 'Enter' });
      expect(input).toHaveValue('1');
    }
    expect(rowsMock).toHaveBeenCalledTimes(calls);
  });

  it('resets the page for filters and empty tables', async () => {
    await openItems();
    fireEvent.change(screen.getByLabelText('Current page'), { target: { value: '3' } });
    fireEvent.keyDown(screen.getByLabelText('Current page'), { key: 'Enter' });
    await screen.findByText('101-121 of 121');
    fireEvent.change(screen.getByDisplayValue('filter column…'), { target: { value: 'id' } });
    fireEvent.click(screen.getByText('Add filter'));
    await screen.findByText('1-1 of 1');
    expect(screen.getByLabelText('Current page')).toHaveValue('1');
    expect(screen.getByLabelText('Current page')).toBeDisabled();
    expect(rowsMock).toHaveBeenLastCalledWith('token', expect.objectContaining({ offset: 0, filters: [expect.objectContaining({ column: 'id' })] }));
    fireEvent.click(screen.getByText('Empty'));
    await screen.findByText('0-0 of 0');
    expect(screen.getByLabelText('Current page')).toBeDisabled();
  });

  it('returns to the last available page when rows are deleted', async () => {
    await openItems();
    fireEvent.change(screen.getByLabelText('Current page'), { target: { value: '3' } });
    fireEvent.keyDown(screen.getByLabelText('Current page'), { key: 'Enter' });
    await screen.findByText('101-121 of 121');
    fireEvent.click(screen.getByText('101', { selector: 'td:not(.rownum)' }));
    itemsTotal = 100;
    fireEvent.click(screen.getByText('Delete row'));
    await screen.findByText('51-100 of 100');
    expect(screen.getByLabelText('Current page')).toHaveValue('2');
    expect(rowsMock).toHaveBeenLastCalledWith('token', expect.objectContaining({ offset: 50 }));
  });
});
