import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import request from '../../utils/request';
import OffersList from './List';

vi.mock('../../utils/request', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}));

const user = vi.hoisted(() => ({ id: 'admin-1', role: 'admin' }));
vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ user }),
}));

const acceptedOffer = {
  id: 'offer-1',
  resume_id: 'resume-1',
  position_id: 'position-1',
  candidate_name: '张三',
  candidate_email: 'zhangsan@example.com',
  salary_monthly: 30000,
  salary_annual: null,
  salary_structure: null,
  position_title: '研发工程师',
  department: '研发部',
  report_to: null,
  work_location: null,
  work_hours: null,
  onboard_date: null,
  probation_months: 3,
  benefits: null,
  bonus: null,
  special_terms: null,
  notes: null,
  valid_until: null,
  status: 'accepted',
  sent_at: '2026-08-20T00:00:00Z',
  accepted_at: '2026-08-21T00:00:00Z',
  actual_onboarded_at: null,
  departed_at: null,
  departure_recorded_by: null,
  departure_reason: null,
  departure_released_hc: null,
  rejected_at: null,
  rejected_reason: null,
  created_at: '2026-08-19T00:00:00Z',
  updated_at: null,
  hiring_manager_id: 'admin-1',
  hiring_manager_name: '管理员',
  can_decide: true,
  position_info: null,
  resume_info: null,
};

describe('OffersList editing', () => {
  afterEach(() => {
    user.role = 'admin';
    cleanup();
    vi.clearAllMocks();
  });

  it('loads the exact linked Offer and opens its onboarding form without submitting', async () => {
    window.history.replaceState(null, '', '/offers?offer_id=offer-1&resume_id=resume-1&position_id=position-1&action=onboarding');
    vi.mocked(request.get).mockImplementation(async (url: string) => {
      if (url === '/offers/offer-1') return acceptedOffer;
      if (url === '/offers/stats') return null;
      return [];
    });
    render(<OffersList />);
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('确认实际入职')).toBeInTheDocument();
    expect(request.get).toHaveBeenCalledWith('/offers/offer-1');
    expect(request.post).not.toHaveBeenCalled();
  });

  it('opens the linked draft at the send confirmation instead of the generic list', async () => {
    window.history.replaceState(null, '', '/offers?offer_id=offer-1&action=send');
    vi.mocked(request.get).mockImplementation(async (url: string) => {
      if (url === '/offers/offer-1') return { ...acceptedOffer, status: 'draft' };
      if (url === '/offers/stats') return null;
      return [];
    });
    render(<OffersList />);
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('变更Offer状态')).toBeInTheDocument();
    expect(request.post).not.toHaveBeenCalled();
  });

  it('preselects the linked candidate when creating their first Offer', async () => {
    window.history.replaceState(null, '', '/offers?resume_id=resume-1&position_id=position-1&action=create');
    vi.mocked(request.get).mockImplementation(async (url: string) => {
      if (url.startsWith('/offers?')) return { items: [], total: 0 };
      if (url === '/offers/stats') return null;
      if (url === '/resumes/resume-1') return { id: 'resume-1', position_id: 'position-1', status: 'interview_passed', candidate_name: '张三', email: 'zhangsan@example.com', position: { title: '研发工程师' } };
      if (url.startsWith('/offer-templates')) return { items: [] };
      return [];
    });
    render(<OffersList />);
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('新建Offer')).toBeInTheDocument();
    expect(within(dialog).getByRole('textbox', { name: '候选人姓名' })).toHaveValue('张三');
    expect(within(dialog).getByRole('textbox', { name: '岗位名称' })).toHaveValue('研发工程师');
    expect(request.get).toHaveBeenCalledWith(expect.stringContaining('resume_id=resume-1'));
    expect(request.post).not.toHaveBeenCalled();
  });

  it('includes an eligible candidate after the first 500 resumes and fills their position', async () => {
    const resumes = Array.from({ length: 500 }, (_, index) => ({
      id: `pending-${index}`, status: 'pending_screening', candidate_name: `待筛选${index}`,
    }));
    const candidate = {
      id: 'passed-501', status: 'interview_passed', candidate_name: '完整列表候选人',
      email: 'passed@example.com', position_id: 'position-101',
    };
    vi.mocked(request.get).mockImplementation(async (url: string) => {
      if (url.startsWith('/offers?')) return { items: [], total: 0 };
      if (url === '/positions') return [{ id: 'position-101', title: '第101个岗位', department: '研发部' }];
      if (url === '/resumes') return [...resumes, candidate];
      if (url.startsWith('/resumes?')) return resumes;
      return { items: [] };
    });

    render(<OffersList />);
    expect(request.get).not.toHaveBeenCalledWith('/resumes');
    fireEvent.click(screen.getByRole('button', { name: /新建Offer/ }));
    await waitFor(() => expect(request.get).toHaveBeenCalledWith('/resumes'));
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '选择候选人（通过面试）' }));
    fireEvent.click(await screen.findByText(/完整列表候选人 - 未知岗位/));
    expect(screen.getByRole('textbox', { name: '候选人姓名' })).toHaveValue('完整列表候选人');
    expect(screen.getByRole('textbox', { name: '岗位名称' })).toHaveValue('第101个岗位');
  });

  it('shows an edit action for an accepted Offer', async () => {
    vi.mocked(request.get).mockImplementation(async (url: string) => {
      if (url.startsWith('/offers?')) {
        return { items: [acceptedOffer], total: 1, page: 1, page_size: 10, total_pages: 1 };
      }
      if (url === '/offers/stats') {
        return {
          total_offers: 1,
          pending_offers: 0,
          sent_offers: 0,
          accepted_offers: 1,
          rejected_offers: 0,
          expired_offers: 0,
          acceptance_rate: 100,
          avg_response_days: 1,
        };
      }
      if (url.startsWith('/positions')) return { items: [] };
      if (url.startsWith('/resumes')) return [];
      return { items: [] };
    });

    render(<OffersList />);

    expect(await screen.findByRole('button', { name: '编辑 张三 的 Offer' })).toBeInTheDocument();
  });

  it('shows a departed Offer as departed instead of onboarded', async () => {
    const departedOffer = {
      ...acceptedOffer,
      status: 'departed',
      actual_onboarded_at: '2026-08-25T00:00:00Z',
      departed_at: '2026-09-01T00:00:00Z',
      departure_recorded_by: 'admin-1',
      departure_reason: '员工主动离职',
      departure_released_hc: true,
    };
    vi.mocked(request.get).mockImplementation(async (url: string) => {
      if (url.startsWith('/offers?')) return { items: [departedOffer], total: 1, page: 1, page_size: 10, total_pages: 1 };
      if (url === '/offers/stats') return { total_offers: 1, pending_offers: 0, sent_offers: 0, accepted_offers: 1, rejected_offers: 0, expired_offers: 0, acceptance_rate: 100, avg_response_days: 1 };
      if (url.startsWith('/positions')) return { items: [] };
      if (url.startsWith('/resumes')) return [];
      return { items: [] };
    });

    render(<OffersList />);

    expect(await screen.findByText('已离职')).toBeInTheDocument();
    expect(screen.queryByText('已入职')).not.toBeInTheDocument();
  });

  it('only lets an admin roll a rejected offer back with a reason', async () => {
    window.history.replaceState(null, '', '/offers');
    const rejected = { ...acceptedOffer, status: 'rejected', accepted_at: null };
    vi.mocked(request.get).mockImplementation(async (url: string) => {
      if (url.startsWith('/offers?')) return { items: [rejected], total: 1 };
      if (url === '/offers/stats') return null;
      return { items: [] };
    });
    user.role = 'hr';
    const view = render(<OffersList />);
    expect(await screen.findByText('已拒绝')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '回退到草稿' })).not.toBeInTheDocument();
    user.role = 'admin';
    view.rerender(<OffersList />);
    const rollback = await screen.findByRole('button', { name: '回退到草稿' });
    expect(rollback.textContent).toBe('');
    const actions = screen.getAllByRole('button', { name: /^(回退到草稿|更正为接受)$/ });
    expect(actions.map(button => button.getAttribute('aria-label'))).toEqual(['回退到草稿', '更正为接受']);
    fireEvent.click(rollback);
    const dialog = within(await screen.findByRole('dialog'));
    fireEvent.click(dialog.getByText('确认回退'));
    expect(await dialog.findByText('请填写回退原因')).toBeInTheDocument();
    expect(request.post).not.toHaveBeenCalled();
    fireEvent.change(dialog.getByRole('textbox'), { target: { value: ' 未发放 ' } });
    fireEvent.click(dialog.getByText('确认回退'));
    await waitFor(() => expect(request.post).toHaveBeenCalledWith('/offers/offer-1/rollback', { reason: '未发放' }));
  });

  it('shows the current rejected status for legacy inconsistent onboarding data', async () => {
    const rejectedOffer = {
      ...acceptedOffer,
      status: 'rejected',
      actual_onboarded_at: '2026-08-25T00:00:00Z',
      rejected_at: '2026-09-01T00:00:00Z',
      rejected_reason: 'personal',
    };
    vi.mocked(request.get).mockImplementation(async (url: string) => {
      if (url.startsWith('/offers?')) {
        return { items: [rejectedOffer], total: 1, page: 1, page_size: 10, total_pages: 1 };
      }
      if (url === '/offers/stats') {
        return {
          total_offers: 1, pending_offers: 0, sent_offers: 0,
          accepted_offers: 0, rejected_offers: 1, expired_offers: 0,
          acceptance_rate: 0, avg_response_days: null,
        };
      }
      if (url.startsWith('/positions')) return { items: [] };
      if (url.startsWith('/resumes')) return [];
      return { items: [] };
    });

    render(<OffersList />);

    expect(await screen.findByText('已拒绝')).toBeInTheDocument();
    expect(screen.queryByText('已入职')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '回退到草稿' })).not.toBeInTheDocument();
  });
});
