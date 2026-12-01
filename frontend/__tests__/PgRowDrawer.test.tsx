import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import PgRowDrawer from '../components/PgRowDrawer';

const columns = [
  { name: 'id', type: 'integer', nullable: false, pk: true, fk: null },
  { name: 'status', type: 'text', nullable: true, pk: false, fk: null },
];

describe('PgRowDrawer', () => {
  it.each([
    { items: [{ value: 3 }], enabled: true },
    [{ value: 3 }, { value: 5 }],
    'visible',
    '',
    3,
    false,
    null,
  ].map((value) => ({ value })))('preserves JSON when editing an enum: %j', ({ value }) => {
    const onSave = vi.fn();
    const cols = [
      columns[0],
      { name: 'status', type: 'USER-DEFINED', nullable: false },
      { name: 'meta', type: 'jsonb', nullable: true },
    ];
    render(
      <PgRowDrawer columns={cols} pk={['id']} mode="edit"
        row={{ id: 1, status: 'pending', meta: value }} onClose={() => {}} onSave={onSave} onDelete={() => {}} />,
    );
    expect(screen.getByLabelText('meta')).toHaveValue(
      value === null ? '' : JSON.stringify(value, null, 2),
    );
    fireEvent.change(screen.getByLabelText('status'), { target: { value: 'approved' } });
    fireEvent.click(screen.getByText('Save'));
    expect(onSave).toHaveBeenCalledWith({ status: 'approved', meta: value });
  });

  it('rejects invalid JSON before saving', () => {
    const onSave = vi.fn();
    const cols = [columns[0], { name: 'meta', type: 'jsonb', nullable: true }];
    render(
      <PgRowDrawer columns={cols} pk={['id']} mode="edit"
        row={{ id: 1, meta: {} }} onClose={() => {}} onSave={onSave} onDelete={() => {}} />,
    );
    fireEvent.change(screen.getByLabelText('meta'), { target: { value: '[object Object]' } });
    fireEvent.click(screen.getByText('Save'));
    expect(onSave).not.toHaveBeenCalled();
    expect(screen.getByText('meta: invalid JSON')).toBeInTheDocument();
  });

  it('rejects a blank non-nullable JSON field on edit', () => {
    const onSave = vi.fn();
    const cols = [columns[0], { name: 'meta', type: 'jsonb', nullable: false }];
    render(
      <PgRowDrawer columns={cols} pk={['id']} mode="edit"
        row={{ id: 1, meta: {} }} onClose={() => {}} onSave={onSave} onDelete={() => {}} />,
    );
    fireEvent.change(screen.getByLabelText('meta'), { target: { value: '' } });
    fireEvent.click(screen.getByText('Save'));
    expect(onSave).not.toHaveBeenCalled();
    expect(screen.getByText('meta: invalid JSON')).toBeInTheDocument();
  });

  it('saves an explicitly quoted empty JSON string', () => {
    const onSave = vi.fn();
    const cols = [columns[0], { name: 'meta', type: 'jsonb', nullable: false }];
    render(
      <PgRowDrawer columns={cols} pk={['id']} mode="edit"
        row={{ id: 1, meta: {} }} onClose={() => {}} onSave={onSave} onDelete={() => {}} />,
    );
    fireEvent.change(screen.getByLabelText('meta'), { target: { value: '""' } });
    fireEvent.click(screen.getByText('Save'));
    expect(onSave).toHaveBeenCalledWith({ meta: '' });
  });

  it('saves a blank nullable JSON field as null', () => {
    const onSave = vi.fn();
    const cols = [columns[0], { name: 'meta', type: 'jsonb', nullable: true }];
    render(
      <PgRowDrawer columns={cols} pk={['id']} mode="edit"
        row={{ id: 1, meta: {} }} onClose={() => {}} onSave={onSave} onDelete={() => {}} />,
    );
    fireEvent.change(screen.getByLabelText('meta'), { target: { value: '' } });
    fireEvent.click(screen.getByText('Save'));
    expect(onSave).toHaveBeenCalledWith({ meta: null });
  });

  it('parses a json column value on save', () => {
    const onSave = vi.fn();
    const cols = [
      { name: 'id', type: 'integer', nullable: false, pk: true, fk: null },
      { name: 'meta', type: 'jsonb', nullable: true, pk: false, fk: null },
    ];
    render(
      <PgRowDrawer columns={cols} pk={['id']} mode="edit"
        row={{ id: 1, meta: {} }} onClose={() => {}} onSave={onSave} onDelete={() => {}} />,
    );
    const ta = screen.getByLabelText('meta') as HTMLTextAreaElement;
    fireEvent.change(ta, { target: { value: '{"a":1}' } });
    fireEvent.click(screen.getByText('Save'));
    expect(onSave).toHaveBeenCalledWith({ meta: { a: 1 } });
  });

  const arrayCols = [
    { name: 'id', type: 'integer', nullable: false, pk: true, fk: null },
    { name: 'tags', type: 'ARRAY', nullable: true, pk: false, fk: null },
  ];

  it('parses JSON array input into a JS array on save', () => {
    const onSave = vi.fn();
    render(
      <PgRowDrawer columns={arrayCols} pk={['id']} mode="edit"
        row={{ id: 1, tags: null }} onClose={() => {}} onSave={onSave} onDelete={() => {}} />,
    );
    fireEvent.change(screen.getByLabelText('tags'), { target: { value: '[1,3]' } });
    fireEvent.click(screen.getByText('Save'));
    expect(onSave).toHaveBeenCalledWith({ tags: [1, 3] });
  });

  it('parses PG {..} array literal input into a JS array on save', () => {
    const onSave = vi.fn();
    render(
      <PgRowDrawer columns={arrayCols} pk={['id']} mode="edit"
        row={{ id: 1, tags: null }} onClose={() => {}} onSave={onSave} onDelete={() => {}} />,
    );
    fireEvent.change(screen.getByLabelText('tags'), { target: { value: '{1,3}' } });
    fireEvent.click(screen.getByText('Save'));
    expect(onSave).toHaveBeenCalledWith({ tags: [1, 3] });
  });

  it('omits blank fields on insert so DB defaults apply', () => {
    const onSave = vi.fn();
    const cols = [
      { name: 'id', type: 'integer', nullable: false, pk: true, fk: null },
      { name: 'name', type: 'text', nullable: false, pk: false, fk: null },
      { name: 'note', type: 'text', nullable: true, pk: false, fk: null },
      { name: 'meta', type: 'jsonb', nullable: false, pk: false, fk: null },
    ];
    render(
      <PgRowDrawer columns={cols} pk={['id']} mode="new"
        row={null} onClose={() => {}} onSave={onSave} onDelete={() => {}} />,
    );
    fireEvent.change(screen.getByLabelText('name'), { target: { value: 'Ada' } });
    fireEvent.click(screen.getByText('Save'));
    expect(onSave).toHaveBeenCalledWith({ name: 'Ada' }); // note omitted
  });

  it('includes a typed (natural) primary key on insert', () => {
    const onSave = vi.fn();
    const cols = [
      { name: 'project_name', type: 'text', nullable: false, pk: true, fk: null },
      { name: 'status', type: 'text', nullable: true, pk: false, fk: null },
    ];
    render(
      <PgRowDrawer columns={cols} pk={['project_name']} mode="new"
        row={null} onClose={() => {}} onSave={onSave} onDelete={() => {}} />,
    );
    fireEvent.change(screen.getByLabelText('project_name'), { target: { value: 'Apollo' } });
    fireEvent.click(screen.getByText('Save'));
    expect(onSave).toHaveBeenCalledWith({ project_name: 'Apollo' });
  });

  it('edits a field and saves only non-pk values', async () => {
    const onSave = vi.fn();
    render(
      <PgRowDrawer columns={columns} pk={['id']} mode="edit"
        row={{ id: 7, status: 'paid' }} onClose={() => {}} onSave={onSave} onDelete={() => {}} />,
    );
    const input = screen.getByLabelText('status') as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'refunded' } });
    fireEvent.click(screen.getByText('Save'));
    expect(onSave).toHaveBeenCalledWith({ status: 'refunded' });
  });
});
