import { ConfigProvider } from 'antd';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import UsersList from './Users';
import request from '../../utils/request';

vi.mock('../../utils/request', () => ({ default: { get: vi.fn(), post: vi.fn() } }));
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: { id: 'admin', role: 'admin' } }) }));

it('allows admins to recover a user with a replacement email after a conflict', async () => {
  const user = userEvent.setup();
  const deleted = {
    id: 'hr1', full_name: '测试用户', deleted_email: 'old@example.com',
    role: 'hr', deleted_at: '2026-12-14T01:00:00Z',
  };
  request.get.mockResolvedValueOnce([]).mockResolvedValueOnce([deleted])
    .mockResolvedValueOnce([{ ...deleted, email: 'new@example.com', is_active: false }]);
  request.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: '邮箱已占用' } } })
    .mockResolvedValueOnce({});
  render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <MemoryRouter><UsersList /></MemoryRouter>
    </ConfigProvider>,
  );
  await user.click(screen.getByRole('button', { name: /用户回收站/ }));
  await waitFor(() => expect(screen.getByRole('dialog', { name: '用户回收站' })).toBeVisible());
  expect(screen.getByRole('heading', { name: '用户管理', hidden: true })).toBeInTheDocument();
  expect(await screen.findByText('old@example.com')).toBeInTheDocument();
  const search = screen.getByPlaceholderText('搜索姓名或原邮箱');
  await user.type(search, 'unknown');
  expect(await screen.findByText('未找到匹配的用户')).toBeInTheDocument();
  await user.clear(search);
  await user.click(await screen.findByRole('button', { name: /恢\s*复/ }));
  const email = await screen.findByDisplayValue('old@example.com');
  await user.click(screen.getByText('确认恢复'));
  expect(await screen.findByText('邮箱已占用')).toBeInTheDocument();
  await user.clear(email);
  await user.type(email, 'new@example.com');
  await user.click(screen.getByText('确认恢复'));
  await waitFor(() => expect(request.post).toHaveBeenLastCalledWith('/auth/users/hr1/restore', { email: 'new@example.com' }));
  expect(await screen.findByText('用户回收站为空')).toBeInTheDocument();
  await user.click(screen.getByText(/^关\s*闭$/));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '用户回收站' })).not.toBeInTheDocument());
  expect(await screen.findByText('new@example.com')).toBeInTheDocument();
}, 15000);
